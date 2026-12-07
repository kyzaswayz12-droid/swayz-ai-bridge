"""Receipt inbox is untrusted storage; root revalidates on transfer.

No plan, budget, provider grant or execution authority is stored here.
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from .signed_correction_approval import DOMAIN,FIELDS,accept_receipt
from .correction_policy import JOB,DIGEST


def record_incoming_receipt(path,raw,signature,*,key,owner,channel,now):
    if not isinstance(raw,bytes) or len(raw)>1024 or not isinstance(signature,str):
        raise ValueError("Invalid receipt")
    if not hmac.compare_digest(hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),signature):
        raise PermissionError("Receipt signature rejected")
    d=json.loads(raw)
    if (not isinstance(d,dict) or set(d)!=FIELDS or d["action"]!="approve_correction"
            or (d["owner"],d["channel"])!=(owner,channel)
            or not JOB.fullmatch(d["child_job"]) or not DIGEST.fullmatch(d["request_sha256"])
            or type(d["max_usd_cents"]) is not int or d["max_usd_cents"]!=5
            or type(d["timestamp"]) is not int or not 0<=now-d["timestamp"]<=60
            or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",d["event_ts"])
            or not 0<=d["timestamp"]-int(d["event_ts"].split(".")[0])<=60
            or not 0<=now-int(d["event_ts"].split(".")[0])<=120):
        raise PermissionError("Receipt scope or freshness rejected")
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p or not p.is_file() or p.stat().st_mode & 0o077:
        raise PermissionError("Private pre-provisioned receipt inbox required")
    with closing(sqlite3.connect(p.as_uri()+"?mode=rw",uri=True,timeout=5)) as db,db:
        db.execute("""CREATE TABLE IF NOT EXISTS incoming_correction_receipts(
            child_job TEXT PRIMARY KEY,event_id TEXT NOT NULL UNIQUE,
            nonce TEXT NOT NULL UNIQUE,raw BLOB NOT NULL,signature TEXT NOT NULL)""")
        try:
            db.execute("INSERT INTO incoming_correction_receipts VALUES(?,?,?,?,?)",
                (d["child_job"],channel+":"+d["event_ts"],d["nonce"],raw,signature))
        except sqlite3.IntegrityError as exc:
            raise PermissionError("Receipt already recorded") from exc
    return {"child_job":d["child_job"],"request_sha256":d["request_sha256"],
            "state":"receipt_pending_privileged_verification","execution_authorised":False,"provider_calls":0}


def transfer_receipt(path,ledger,*,child_job,key,owner,channel,now):
    """Root dispatcher must call with independently selected protected ledger."""
    p=Path(path)
    if os.geteuid()!=0:
        raise PermissionError("Privileged receipt transfer required")
    if not p.is_absolute() or p.resolve()!=p or not p.is_file():
        raise PermissionError("Receipt inbox unavailable")
    target=Path(ledger.db.execute("PRAGMA database_list").fetchone()[2])
    if not target.is_absolute() or target.resolve()!=target or target.samefile(p):
        raise PermissionError("Separate protected planning storage required")
    if target.stat().st_uid!=0 or target.stat().st_mode & 0o077:
        raise PermissionError("Private root-owned planning ledger required")
    for parent in target.parents:
        if parent.stat().st_uid!=0 or parent.stat().st_mode & 0o022:
            raise PermissionError("Unprotected planning directory")
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        row=db.execute("SELECT raw,signature FROM incoming_correction_receipts WHERE child_job=?",(child_job,)).fetchone()
    if row is None:
        raise PermissionError("No receipt")
    if json.loads(row[0]).get("child_job")!=child_job:
        raise PermissionError("Receipt identity mismatch")
    return accept_receipt(ledger,*row,key=key,owner=owner,channel=channel,now=now)


def contains_receipt(path,child_job):
    """Read-only routing hint, never an approval or execution authority."""
    if not isinstance(child_job,str) or not JOB.fullmatch(child_job):
        return False
    p=Path(path)
    if not p.is_absolute() or p.resolve()!=p or not p.is_file():
        raise PermissionError("Correction inbox unavailable")
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        row=db.execute("SELECT type FROM sqlite_master WHERE name='incoming_correction_receipts'").fetchone()
        if row is None:
            return False
        if row!=("table",):
            raise PermissionError("Invalid receipt inbox schema")
        return db.execute("SELECT 1 FROM incoming_correction_receipts WHERE child_job=?",(child_job,)).fetchone() is not None
