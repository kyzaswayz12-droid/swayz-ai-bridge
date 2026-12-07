"""One-shot unprivileged staging service. Never imports staged code."""
import json
import os
import pwd
import stat
from pathlib import Path
from datetime import datetime,timezone
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .release_retrieval import retrieve_and_stage
from .release_staging import GitHubReleaseReader
from .release_authority import SHA

CONFIG=Path("/etc/swayz-arm")
STATE=Path("/var/lib/swayz-arm-stage")
ACCOUNT="swayzstage"

def read_fixed(path,limit,*,owner=0,private=False):
    if not path.is_absolute() or path.resolve()!=path:
        raise PermissionError("Fixed non-symlink input required")
    for parent in path.parents:
        info=parent.stat()
        if info.st_uid!=0 or info.st_mode&0o022:
            raise PermissionError("Protected input ancestry required")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=owner
                or info.st_mode&0o022 or (private and info.st_mode&0o077)
                or info.st_size>limit):
            raise PermissionError("Protected input required")
        data=stream.read(limit+1)
    if len(data)>limit:
        raise ValueError("Input exceeds limit")
    return data

def run():
    uid=os.geteuid()
    if uid==0 or uid!=pwd.getpwnam(ACCOUNT).pw_uid:
        raise PermissionError("Dedicated nonroot staging account required")
    config=json.loads(read_fixed(CONFIG/"stage-policy.json",4096))
    if set(config)!={"enabled","host","target","current_commit"} or config["enabled"] is not True:
        raise PermissionError("Staging disabled")
    if (config["host"],config["target"]) not in {
            ("droplet-2","development-agent"),("droplet-1","slack-bridge")}:
        raise PermissionError("Host and target mismatch")
    if not isinstance(config["current_commit"],str) or not SHA.fullmatch(config["current_commit"]):
        raise PermissionError("Pinned installed commit required")
    release_key=Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"release-public.key",32))
    owner_key=Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"owner-public.key",32))
    release=json.loads(read_fixed(CONFIG/"inbox/release.json",32768))
    approval=json.loads(read_fixed(CONFIG/"inbox/approval.json",32768))
    # systemd LoadCredential supplies a private per-service credential copy.
    credential_dir=Path("/run/credentials/swayz-arm-stage.service")
    credential=credential_dir/"github-token"
    fd=os.open(credential,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size>1024 or info.st_mode&0o077:
            raise PermissionError("Private service credential required")
        token=stream.read(1025).decode("ascii").strip()
    if len(token)>1024:
        raise ValueError("Credential exceeds limit")
    result=retrieve_and_stage(release,approval,policy={
        "release_key":release_key,"owner_key":owner_key,
        "now":datetime.now(timezone.utc),"expected_host":config["host"],
        "target":config["target"],"current_commit":config["current_commit"]},
        reader=GitHubReleaseReader(token),staging_root=STATE)
    return {"state":result["state"],"release_sha256":result["admission"]["release_sha256"],
            "commit":result["admission"]["commit"],"file_count":len(result["files"]),
            "execution_authorised":False}

if __name__=="__main__":
    try:
        print(json.dumps(run(),sort_keys=True))
    except Exception as exc:
        # Never publish credentials, URLs, response bodies or raw exception text.
        print("ARM_STAGE_FAILED",type(exc).__name__)
        raise SystemExit(1) from None
