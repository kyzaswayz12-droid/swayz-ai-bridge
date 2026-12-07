"""Offline receipt verifier. Not wired to Slack or the paid dispatcher.

A correction request predates its approval event; its planned child identity
is distinct from the Slack event identity. A trusted bridge must authenticate
the actual Slack event before signing. Acceptance grants no execution right.
"""
import hashlib
import hmac
import json
import re

from .correction_policy import JOB, DIGEST

DOMAIN = b"SWAYZ-CORRECTION-APPROVAL-V1\0"
FIELDS = {"action","child_job","request_sha256","owner","channel","event_ts",
          "timestamp","nonce","max_usd_cents"}


def accept_receipt(ledger, raw, signature, *, key, owner, channel, now):
    if (not isinstance(key,bytes) or len(key)<32 or not isinstance(raw,bytes)
            or len(raw)>1024 or not isinstance(signature,str)
            or not DIGEST.fullmatch(signature)):
        raise ValueError("Invalid receipt")
    if not hmac.compare_digest(hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),signature):
        raise PermissionError("Invalid receipt signature")
    d=json.loads(raw)
    if not isinstance(d,dict) or set(d)!=FIELDS:
        raise ValueError("Invalid receipt schema")
    if json.dumps(d,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")!=raw:
        raise ValueError("Noncanonical receipt")
    if (not all(isinstance(d[k],str) for k in FIELDS-{"timestamp","max_usd_cents"})
            or not JOB.fullmatch(d["child_job"]) or not DIGEST.fullmatch(d["request_sha256"])
            or not re.fullmatch(r"[a-f0-9]{32,64}",d["nonce"])
            or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",d["event_ts"])
            or type(d["timestamp"]) is not int or type(now) is not int):
        raise ValueError("Invalid receipt identity")
    event=int(d["event_ts"].split(".")[0])
    if (not isinstance(owner,str) or not re.fullmatch(r"[UW][A-Z0-9]{2,31}",owner)
            or not isinstance(channel,str) or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",channel)
            or (d["owner"],d["channel"])!=(owner,channel)
            or d["action"]!="approve_correction" or type(d["max_usd_cents"]) is not int
            or d["max_usd_cents"]!=5 or not 0<=now-d["timestamp"]<=60
            or not 0<=d["timestamp"]-event<=60 or not 0<=now-event<=120):
        raise PermissionError("Receipt outside owner, scope, budget or freshness policy")
    db=ledger.db
    db.execute("""CREATE TABLE IF NOT EXISTS correction_receipts(
        child_job TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL UNIQUE,
        nonce TEXT NOT NULL UNIQUE, event_id TEXT NOT NULL UNIQUE,
        receipt_sha256 TEXT NOT NULL, signed_request BLOB NOT NULL,
        signature TEXT NOT NULL)""")
    db.execute("BEGIN IMMEDIATE")
    try:
        row=db.execute("""SELECT r.request_sha256,r.document,p.root_job,p.parent_job,p.attempt,p.evidence_sha256
          FROM correction_requests r JOIN correction_plans p ON r.child_job=p.child_job
          WHERE r.child_job=?""",(d["child_job"],)).fetchone()
        if row is None or row[0]!=d["request_sha256"]:
            raise PermissionError("Unknown correction request")
        document=json.loads(row[1])
        claimed=document.pop("request_sha256")
        actual=hashlib.sha256(json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()
        if (claimed!=actual or actual!=row[0] or document["child_job"]!=d["child_job"]
                or (document["root_job"],document["parent_job"],document["attempt"],document["failure_evidence_sha256"])!=row[2:]
                or document["reservation_usd"]!="0.05" or document["execution_authorised"] is not False):
            raise PermissionError("Correction request integrity failure")
        import sqlite3
        try:
            db.execute("INSERT INTO correction_receipts VALUES(?,?,?,?,?,?,?)",
                       (d["child_job"],actual,d["nonce"],channel+":"+d["event_ts"],
                        hashlib.sha256(raw).hexdigest(),raw,signature))
        except sqlite3.IntegrityError as exc:
            raise PermissionError("Correction receipt already used") from exc
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {"child_job":d["child_job"],"request_sha256":actual,
            "state":"signed_receipt_recorded","execution_authorised":False,"provider_calls":0}
