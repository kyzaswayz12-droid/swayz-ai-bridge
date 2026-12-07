"""Read-only retrieval of the approved commit, with no runner shell access.

Build a deterministic ZIP from exact GitHub blobs rather than trusting an
arbitrary CI artifact. The signed manifest binds the resulting ZIP digest.
No code is imported or executed from the retrieved tree.
"""
import base64
import hashlib
import io
import re
import zipfile
from .release_staging import allowed_path,MAX_ARCHIVE,MAX_EXPANDED,MAX_FILES
from .release_authority import SHA


def git_blob_sha(data):
    return hashlib.sha1(b"blob "+str(len(data)).encode("ascii")+b"\0"+data).hexdigest()


def target_tree(reader,commit,target):
    if not isinstance(commit,str) or not SHA.fullmatch(commit):
        raise ValueError("Exact commit required")
    if target not in ("development-agent","slack-bridge"):
        raise PermissionError("Unapproved target")
    info=reader.get_json("/git/commits/"+commit)
    tree=info.get("tree",{}).get("sha")
    if info.get("sha")!=commit or not isinstance(tree,str) or not SHA.fullmatch(tree):
        raise PermissionError("Git commit identity mismatch")
    result=reader.get_json("/git/trees/"+tree+"?recursive=1")
    entries=result.get("tree")
    if result.get("sha")!=tree or result.get("truncated") is not False or not isinstance(entries,list):
        raise PermissionError("Complete pinned Git tree required")
    prefix="dev-agent/" if target=="development-agent" else ""
    code_prefix="dev-agent/agent/" if target=="development-agent" else "app/"
    selected={}
    total=0
    seen=set()
    for entry in entries:
        name=entry.get("path")
        if not isinstance(name,str) or not name.startswith(code_prefix):
            continue
        path=name[len(prefix):]
        if not allowed_path(path,target):
            continue
        sha=entry.get("sha")
        size=entry.get("size")
        if (entry.get("type")!="blob" or entry.get("mode") not in ("100644","100755")
                or not isinstance(sha,str) or not SHA.fullmatch(sha)
                or type(size) is not int or not 0<=size<=MAX_EXPANDED
                or path.casefold() in seen):
            raise PermissionError("Unsafe Git tree entry")
        seen.add(path.casefold())
        selected[path]=(sha,size)
        total+=size
        if total>MAX_EXPANDED or len(selected)>MAX_FILES:
            raise PermissionError("Pinned source exceeds limits")
    if not selected:
        raise PermissionError("Empty release scope")
    return selected


def build_archive(reader,commit,target):
    entries=target_tree(reader,commit,target)
    output=io.BytesIO()
    with zipfile.ZipFile(output,"w",compression=zipfile.ZIP_STORED) as archive:
        for path,(sha,size) in sorted(entries.items()):
            blob=reader.get_json("/git/blobs/"+sha)
            if (blob.get("sha")!=sha or blob.get("size")!=size
                    or blob.get("encoding")!="base64" or not isinstance(blob.get("content"),str)):
                raise PermissionError("Git blob identity mismatch")
            data=base64.b64decode("".join(blob["content"].split()),validate=True)
            if len(data)!=size or git_blob_sha(data)!=sha:
                raise PermissionError("Git blob content mismatch")
            entry=zipfile.ZipInfo(path,date_time=(1980,1,1,0,0,0))
            entry.create_system=3
            entry.external_attr=0o100644<<16
            entry.compress_type=zipfile.ZIP_STORED
            archive.writestr(entry,data)
            if output.tell()>MAX_ARCHIVE:
                raise PermissionError("Archive exceeds signed release limit")
    result=output.getvalue()
    if len(result)>MAX_ARCHIVE:
        raise PermissionError("Archive exceeds signed release limit")
    return result


def retrieve_approved_archive(reader,admission):
    archive=build_archive(reader,admission["commit"],admission["target"])
    if len(archive)!=admission["artifact_bytes"] or hashlib.sha256(archive).hexdigest()!=admission["artifact_sha256"]:
        raise PermissionError("Built archive differs from independently signed release")
    return archive


def retrieve_and_stage(release,approval,*,policy,reader,staging_root):
    """Verify signed scope and CI before fetching any source; never execute it."""
    import os
    import tempfile
    from pathlib import Path
    from .release_authority import verify_admission
    from .release_staging import verify_ci,stage_release
    admission=verify_admission(release,approval,**policy)
    verify_ci(admission,reader)
    root=Path(staging_root)
    if not root.is_absolute() or root.resolve()!=root or not root.is_dir():
        raise PermissionError("Private staging root required")
    info=root.stat()
    if info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("Private staging root required")
    if os.path.lexists(root/admission["release_sha256"]):
        raise FileExistsError("Release already staged")
    data=retrieve_approved_archive(reader,admission)
    # Temporary file remains private and is removed on all exit paths.
    with tempfile.TemporaryDirectory(prefix=".retrieve-",dir=root) as folder:
        artifact=Path(folder)/"release.zip"
        fd=os.open(artifact,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Stage verifies signatures, CI and archive digest again.
        return stage_release(release,approval,policy=policy,reader=reader,
                             artifact=artifact,staging_root=root)
