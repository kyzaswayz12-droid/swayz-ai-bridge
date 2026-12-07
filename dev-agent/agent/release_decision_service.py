"""Opt-in decision ledger adapter. No installation or owner private key access."""
import os
import stat
import time
import re
from pathlib import Path
from .release_decisions import ReleaseDecisions

def private_file(path):
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p:
        raise PermissionError("Pinned private file required")
    info=p.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
        raise PermissionError("Service-owned private file required")
    return p

def build_decision_handler(env):
    if env.get("SWAYZ_ARM_DECISIONS_ENABLED")!="1":
        return None
    owner=env.get("SWAYZ_ARM_OWNER","")
    channel=env.get("SWAYZ_ARM_CHANNEL","")
    if not re.fullmatch(r"[UW][A-Z0-9]{2,31}",owner) or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",channel):
        raise PermissionError("Pinned owner and channel required")
    key_path=private_file(env["SWAYZ_ARM_RECEIPT_KEY_FILE"])
    fd=os.open(key_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077:
            raise PermissionError("Private receipt key required")
        key=f.read(129)
    if not 32<=len(key)<=128:
        raise PermissionError("Invalid receipt key")
    ledger=private_file(env["SWAYZ_ARM_DECISION_DB"])
    parent=ledger.parent.stat()
    if parent.st_uid!=os.geteuid() or parent.st_mode&0o077:
        raise PermissionError("Private ledger directory required")
    def handle(raw,signature):
        private_file(ledger)
        store=ReleaseDecisions(ledger)
        try:
            return store.decide(raw,signature,key=key,owner=owner,channel=channel,now=int(time.time()))
        finally:
            store.close()
    return handle
