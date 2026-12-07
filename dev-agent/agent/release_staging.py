"""Bounded, non-executing release staging.

The retrieval account is unprivileged. No shell, systemd, Docker, install
or signing operations. Root must independently reverify before promotion.
"""
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path
from datetime import datetime,timezone
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler
from .release_authority import REPOSITORY,verify_admission,canonical

API="https://api.github.com/repos/"+REPOSITORY
WORKFLOW_ID=377908586
RELEASE_BRANCH="feature/held-task-operator-promotion-from-current"
MAX_ARCHIVE=64*1024*1024
MAX_EXPANDED=128*1024*1024
MAX_FILES=4096
REQUIRED_JOBS=frozenset({"test","development-agent","docker"})


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise PermissionError("Unexpected GitHub redirect")


class GitHubReleaseReader:
    """Fixed repository API only; no bearer token forwarded to redirects."""
    def __init__(self,token):
        if not isinstance(token,str) or not token or len(token)>1024 or any(c.isspace() for c in token):
            raise ValueError("Read-only GitHub credential required")
        self.token=token
        self.opener=build_opener(ProxyHandler({}),NoRedirect())

    def get_json(self,path):
        if not (re.fullmatch(r"/actions/runs/[0-9]+(?:/jobs\?per_page=100)?",path)
                or re.fullmatch(r"/git/(?:commits|blobs)/[a-f0-9]{40}",path)
                or re.fullmatch(r"/git/trees/[a-f0-9]{40}\?recursive=1",path)):
            raise PermissionError("Unapproved GitHub API route")
        req=Request(API+path,headers={"Authorization":"Bearer "+self.token,
            "Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"})
        with self.opener.open(req,timeout=15) as response:
            limit=8*1024*1024
            data=response.read(limit+1)
        if len(data)>limit:
            raise ValueError("GitHub response too large")
        return json.loads(data)


def verify_ci(admission,reader):
    run_id=admission["ci_run_id"]
    if type(run_id) is not int or run_id<=0:
        raise ValueError("Invalid CI identity")
    run=reader.get_json("/actions/runs/"+str(run_id))
    if (run.get("id")!=run_id or run.get("workflow_id")!=WORKFLOW_ID
            or run.get("head_sha")!=admission["commit"]
            or run.get("head_branch")!=RELEASE_BRANCH
            or run.get("event")!="push" or run.get("status")!="completed"
            or run.get("conclusion")!="success"
            or run.get("head_repository",{}).get("full_name")!=REPOSITORY
            or run.get("repository",{}).get("full_name")!=REPOSITORY
            or type(run.get("run_attempt")) is not int or run["run_attempt"]<1):
        raise PermissionError("Exact maintained release CI not verified")
    jobs=reader.get_json("/actions/runs/"+str(run_id)+"/jobs?per_page=100")
    entries=jobs.get("jobs")
    if not isinstance(entries,list) or jobs.get("total_count")!=len(entries) or len(entries)>100:
        raise PermissionError("Incomplete CI jobs")
    names=[j.get("name") for j in entries]
    if len(set(names))!=len(names) or not REQUIRED_JOBS<=set(names):
        raise PermissionError("Required CI jobs missing or ambiguous")
    if any(j.get("run_id")!=run_id or j.get("run_attempt")!=run["run_attempt"]
           or j.get("status")!="completed" or j.get("conclusion")!="success" for j in entries):
        raise PermissionError("CI jobs not all successful for exact attempt")
    return {"run_id":run_id,"run_attempt":run["run_attempt"],"jobs":sorted(names)}


def read_artifact(path,admission):
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p:
        raise PermissionError("Absolute non-symlink artifact required")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        size=admission["artifact_bytes"]
        if (not stat.S_ISREG(info.st_mode) or type(size) is not int
                or not 1<=size<=MAX_ARCHIVE or info.st_size!=size):
            raise PermissionError("Artifact size or type mismatch")
        data=f.read(size+1)
    if len(data)!=size or hashlib.sha256(data).hexdigest()!=admission["artifact_sha256"]:
        raise PermissionError("Signed artifact digest mismatch")
    return data


def allowed_path(name,target):
    if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*",name):
        return False
    parts=name.split("/")
    if len(parts)>16 or len(name)>240 or any(p in (".","..") or p.startswith(".") for p in parts):
        return False
    # Code-only allowlist. No deployment scripts, service units, credentials,
    # database files, shell hooks, trading directories or runner configuration.
    prefix="agent/" if target=="development-agent" else "app/"
    return name.startswith(prefix) and name.endswith(".py") and not any(
        p.lower() in {"trading","learner","credentials","secrets"} for p in parts)


def stage_release(release,approval,*,policy,reader,artifact,staging_root):
    admission=verify_admission(release,approval,**policy)
    ci=verify_ci(admission,reader)
    data=read_artifact(artifact,admission)
    root=Path(staging_root)
    if not root.is_absolute() or root.resolve()!=root or not root.is_dir():
        raise PermissionError("Private staging root required")
    info=root.stat()
    if info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("Private staging ownership required")
    dest=root/admission["release_sha256"]
    if os.path.lexists(dest):
        raise FileExistsError("Release already staged")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries=archive.infolist()
        if not 1<=len(entries)<=MAX_FILES or sum(e.file_size for e in entries)>MAX_EXPANDED:
            raise ValueError("Archive limits exceeded")
        seen=set()
        for entry in entries:
            mode=(entry.external_attr>>16)&0xffff
            kind=stat.S_IFMT(mode)
            name=entry.filename
            if (entry.is_dir() or not allowed_path(name,admission["target"])
                    or name.casefold() in seen or kind not in (0,stat.S_IFREG)
                    or mode&0o7000 or entry.flag_bits&1
                    or entry.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)):
                raise PermissionError("Unsafe or out-of-scope archive entry")
            seen.add(name.casefold())
        # No extractall: create only validated regular files under a private
        # fresh directory; verify lengths and CRC through ZipFile.read.
        temporary=Path(tempfile.mkdtemp(prefix=".stage-",dir=root))
        try:
            hashes={}
            for entry in entries:
                content=archive.read(entry)
                if len(content)!=entry.file_size:
                    raise PermissionError("Archive member size mismatch")
                path=temporary/entry.filename
                path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,"wb") as f:
                    f.write(content)
                    f.flush()
                    os.fsync(f.fileno())
                hashes[entry.filename]=hashlib.sha256(content).hexdigest()
            result={"state":"staged_not_installed","admission":admission,"ci":ci,
                    "files":hashes,"execution_authorised":False}
            with (temporary/"staging.json").open("xb") as f:
                f.write(canonical(result))
                f.flush()
                os.fsync(f.fileno())
            # Atomic no-overwrite publication is enforced by a directory
            # claim; a crashed/partial claim is not silently retried.
            dest.mkdir(mode=0o700)
            os.rename(temporary,dest/"payload")
            fd=os.open(dest,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if temporary.exists():
                import shutil
                shutil.rmtree(temporary)
    return {**result,"staging_path":str(dest/"payload")}
