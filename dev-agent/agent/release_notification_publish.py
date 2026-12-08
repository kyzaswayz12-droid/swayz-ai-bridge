"""Trusted publication boundary. Does not create signatures or install releases."""
import os
import stat
from pathlib import Path
from .release_authority import canonical,digest,verify_signed,RELEASE_DOMAIN
from .release_notifications import review_message
from .release_status_reporting import status_message
from .release_transaction import write_atomic
from .release_decisions import HOSTS

INBOX=Path("/etc/swayz-arm/notification-inbox")

def checked_review(review,release,release_key):
    review_message(review)
    r=verify_signed(release,release_key,RELEASE_DOMAIN)
    if (digest(r)!=review["release_sha256"] or HOSTS.get(review["host"])!=review["target"]
            or any(r[k]!=review[k] for k in ("commit","previous_commit","target","artifact_sha256","ci_run_id","expires_at"))):
        raise PermissionError("Review does not match signed release")
    return r

def publish_record(name,record):
    if os.geteuid()!=0 or name not in ("review.json","status.json"):
        raise PermissionError("Protected publisher required")
    for directory in (INBOX,*INBOX.parents):
        info=directory.stat()
        if (directory.resolve()!=directory or not stat.S_ISDIR(info.st_mode)
                or info.st_uid!=0 or info.st_mode&0o022):
            raise PermissionError("Protected inbox ancestry required")
    # Public signatures and release metadata only; no secrets.
    data=canonical(record)
    if len(data)>65536:
        raise ValueError("Oversized notification")
    # write_atomic uses 0600; publish readable metadata atomically via
    # a temporary file with explicit read-only permissions.
    import tempfile
    from .release_transaction import sync_dir
    fd,temp=tempfile.mkstemp(prefix=".notify-",dir=INBOX)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(),0o644)
            os.fsync(f.fileno())
        os.replace(temp,INBOX/name)
        sync_dir(INBOX)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)

def publish_review(review,release,*,release_key,now):
    r=checked_review(review,release,release_key)
    if type(now) is not int or not r["issued_at"]<=now<r["expires_at"]:
        raise PermissionError("Expired review")
    publish_record("review.json",{"request":review,"release":release})

def publish_status(review,release,status,*,release_key,status_key,now):
    checked_review(review,release,release_key)
    status_message(status,status_key=status_key,host=review["host"],target=review["target"],
        release_sha256=review["release_sha256"],commit=review["commit"],
        previous_commit=review["previous_commit"],now=now)
    publish_record("status.json",{"review":review,"release":release,"status":status})
