"""One-shot release preparation and notification scheduler.

Only a pinned candidate supplied by protected operator policy is considered.
Never discovers arbitrary branches, signs, installs or invokes model providers.
"""
import json
import os
import pwd
import stat
import time
from pathlib import Path
from .release_stage_service import read_fixed
from .release_staging import GitHubReleaseReader,allowed_path
from .release_preparation import prepare_proposal
from .release_transaction import write_atomic,sync_dir
from .release_authority import canonical,SHA
from .release_slack_delivery import deliver_pending

CONFIG=Path("/etc/swayz-arm")
STATE=Path("/var/lib/swayz-arm-scheduler")
ACCOUNT="swayzarmscheduler"

def run_preparation(policy,reader,root,*,now):
    fields={"enabled","host","target","commit","current_commit","ci_run_id","approved_files"}
    if not isinstance(policy,dict) or set(policy)!=fields or policy["enabled"] is not True:
        raise PermissionError("Explicit preparation policy required")
    files=policy["approved_files"]
    if (not isinstance(files,list) or not files or len(files)>4096
            or any(not allowed_path(p,policy["target"]) for p in files)
            or len(set(files))!=len(files)):
        raise PermissionError("Reviewed inventory required")
    root=Path(root)
    if not root.is_absolute() or root.resolve()!=root or not root.is_dir():
        raise PermissionError("Private proposal root required")
    info=root.stat()
    if info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("Private proposal ownership required")
    # Stable identity prevents timer retries from regenerating a previously
    # prepared or interrupted proposal with a new expiry.
    from .release_authority import digest
    ident=digest({k:policy[k] for k in fields-{"enabled"}})
    dest=root/ident
    try:
        dest.mkdir(mode=0o700)
        sync_dir(root)
    except FileExistsError:
        return {"state":"already_claimed","proposal_id":ident,"execution_authorised":False}
    proposal,archive=prepare_proposal(reader,host=policy["host"],target=policy["target"],
        commit=policy["commit"],current_commit=policy["current_commit"],
        ci_run_id=policy["ci_run_id"],now=now,approved_files=frozenset(files))
    write_atomic(dest/"archive.zip",archive)
    write_atomic(dest/"proposal.json",canonical(proposal))
    sync_dir(dest)
    return {"state":proposal["state"],"proposal_id":ident,
            "release_sha256":proposal["release_sha256"],"execution_authorised":False}

def run():
    uid=os.geteuid()
    if uid==0 or uid!=pwd.getpwnam(ACCOUNT).pw_uid:
        raise PermissionError("Dedicated scheduler account required")
    policy=json.loads(read_fixed(CONFIG/"scheduler-policy.json",1024*1024))
    if policy.get("enabled") is not True:
        return {"state":"disabled","execution_authorised":False}
    token_path=Path("/run/credentials/swayz-arm-scheduler.service/github-token")
    fd=os.open(token_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>1024:
            raise PermissionError("Private scheduler credential required")
        token=f.read(1025).decode("ascii").strip()
    return run_preparation(policy,GitHubReleaseReader(token),STATE,now=int(time.time()))
