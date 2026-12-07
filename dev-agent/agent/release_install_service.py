"""Protected release preparation adapter. No production service activation.

The root-controlled installer verifies independently signed inputs and
reconstructs the archive from GitHub; it never trusts staging metadata.
Promotion is intentionally withheld until the service lifecycle adapter
and independent runtime validation have been accepted.
"""
import json
import os
import stat
from pathlib import Path
from datetime import datetime,timezone
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .release_stage_service import read_fixed
from .release_authority import verify_admission,SHA,canonical
from .release_staging import GitHubReleaseReader,verify_ci
from .release_retrieval import retrieve_approved_archive
from .release_transaction import ReleaseTransaction,archive_files,write_atomic,sync_dir

CONFIG=Path("/etc/swayz-arm")
ROOT=Path("/var/lib/swayz-arm-install")
TARGETS={"droplet-1":"slack-bridge","droplet-2":"development-agent"}


def protected_root(target):
    if os.geteuid()!=0 or target not in TARGETS.values():
        raise PermissionError("Privileged fixed release target required")
    root=ROOT/target
    for path in (root,*root.parents):
        info=path.stat()
        if (path.resolve()!=path or not stat.S_ISDIR(info.st_mode)
                or info.st_uid!=0 or info.st_mode&0o022):
            raise PermissionError("Protected release directory required")
    if root.stat().st_mode&0o077:
        raise PermissionError("Private release directory required")
    tx=ReleaseTransaction.__new__(ReleaseTransaction)
    tx._initialize(root,production=True)
    return tx


def prepare():
    """Produce a root-owned candidate and backup record; never switch services."""
    if os.geteuid()!=0:
        raise PermissionError("Root release manager required")
    config=json.loads(read_fixed(CONFIG/"install-policy.json",4096,private=True))
    if (set(config)!={"enabled","host","target","current_commit","mode"}
            or config["enabled"] is not True or config["mode"]!="prepare_only"
            or TARGETS.get(config["host"])!=config["target"]
            or not isinstance(config["current_commit"],str)
            or not SHA.fullmatch(config["current_commit"])):
        raise PermissionError("Installation preparation not enabled")
    release=json.loads(read_fixed(CONFIG/"inbox/release.json",32768,private=True))
    approval=json.loads(read_fixed(CONFIG/"inbox/approval.json",32768,private=True))
    policy={"release_key":Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"release-public.key",32)),
            "owner_key":Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"owner-public.key",32)),
            "now":datetime.now(timezone.utc),"expected_host":config["host"],
            "target":config["target"],"current_commit":config["current_commit"]}
    admission=verify_admission(release,approval,**policy)
    token=read_fixed(CONFIG/"github-install-read-token",1024,private=True).decode("ascii").strip()
    reader=GitHubReleaseReader(token)
    ci=verify_ci(admission,reader)
    data=retrieve_approved_archive(reader,admission)
    files=archive_files(data,admission)
    tx=protected_root(config["target"])
    with tx.lock():
        if tx.journal.exists():
            tx._recover()
        old=tx.read(tx.current)
        if old["commit"]!=admission["previous_commit"]:
            raise PermissionError("Installed baseline mismatch")
        tx.verify_generation(old["commit"],old["files"])
        # Recheck both approvals and CI after network retrieval, before writes.
        policy["now"]=datetime.now(timezone.utc)
        if verify_admission(release,approval,**policy)!=admission:
            raise PermissionError("Release admission changed")
        if verify_ci(admission,reader)!=ci:
            raise PermissionError("CI attempt changed during retrieval")
        folder=tx.root/"prepared"
        folder.mkdir(mode=0o700,exist_ok=True)
        if folder.resolve()!=folder or folder.stat().st_uid!=0 or folder.stat().st_mode&0o077:
            raise PermissionError("Protected preparation directory required")
        candidate=folder/admission["release_sha256"]
        candidate.mkdir(mode=0o700)
        # Store authenticated archive, not mutable extracted source from staging.
        write_atomic(candidate/"archive.zip",data)
        document={"state":"prepared_not_activated","admission":admission,
                  "ci":ci,"previous":old,
                  "files":{name:__import__("hashlib").sha256(content).hexdigest() for name,content in files.items()},
                  "execution_authorised":False}
        write_atomic(candidate/"record.json",canonical(document))
        sync_dir(folder)
        return {"state":document["state"],"release_sha256":admission["release_sha256"],
                "commit":admission["commit"],"backup_commit":old["commit"],
                "file_count":len(files),"execution_authorised":False}
