"""Read-only correction budget preflight, not a reservation or grant.

Production must authenticate predecessor evidence, consume approval once,
and atomically reserve both provider holds before issuing any grant.
This module intentionally cannot spend, dispatch or settle funds.
"""
import hashlib
import hmac
import json
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3

from .correction_policy import JOB
from .signed_correction_approval import DOMAIN, FIELDS
from .development_provider_context import encode_development_context
from .collaboration_cost_preview import preview_task
from .split_provider_authority import OPENAI_OUTPUT_TOKENS
from .executor_ledger_compatibility import verify_executor_ledger


def preflight(ledger, *, child_job, key, owner, channel, now,
              original_context, gbp_budget_db, approved_fx, corrective_context=None):
    if not isinstance(child_job,str) or not JOB.fullmatch(child_job):
        raise ValueError("Invalid correction identity")
    if not isinstance(key,bytes) or len(key)<32:
        raise ValueError("Invalid control key")
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Aware clock required")
    if not isinstance(approved_fx,Decimal) or not approved_fx.is_finite() or approved_fx<=0:
        raise ValueError("Approved FX required")
    row=ledger.db.execute("""SELECT r.document,r.request_sha256,a.signed_request,a.signature,
             a.receipt_sha256,p.root_job,p.parent_job,p.attempt,p.evidence_sha256,p.reservation_usd
             FROM correction_requests r JOIN correction_receipts a ON a.child_job=r.child_job
             AND a.request_sha256=r.request_sha256 JOIN correction_plans p ON p.child_job=r.child_job
             WHERE r.child_job=?""",(child_job,)).fetchone()
    if row is None:
        raise PermissionError("Correction approval missing")
    document=json.loads(row[0])
    claimed=document.pop("request_sha256")
    canonical=json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    raw,signature=row[2:4]
    if (claimed!=row[1] or hashlib.sha256(canonical).hexdigest()!=claimed
            or hashlib.sha256(raw).hexdigest()!=row[4]
            or not hmac.compare_digest(hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),signature)):
        raise PermissionError("Correction integrity failure")
    receipt=json.loads(raw)
    if (set(receipt)!=FIELDS or receipt["action"]!="approve_correction"
            or receipt["child_job"]!=child_job or receipt["request_sha256"]!=claimed
            or (receipt["owner"],receipt["channel"])!=(owner,channel)
            or type(receipt["max_usd_cents"]) is not int or receipt["max_usd_cents"]!=5
            or type(receipt["timestamp"]) is not int):
        raise PermissionError("Receipt scope mismatch")
    event=int(receipt["event_ts"].split(".")[0])
    current=int(now.timestamp())
    if not (0<=current-receipt["timestamp"]<=60 and
            0<=receipt["timestamp"]-event<=60 and 0<=current-event<=120):
        raise PermissionError("Fresh approval required")
    if (document["child_job"]!=child_job or
            (document["root_job"],document["parent_job"],document["attempt"],
             document["failure_evidence_sha256"],document["reservation_usd"])!=row[5:]
            or type(document["attempt"]) is not int or not 1<=document["attempt"]<=3
            or document["reservation_usd"]!="0.05"):
        raise PermissionError("Planning scope mismatch")
    task=encode_development_context(original_context)
    if hashlib.sha256(task.encode("ascii")).hexdigest()!=document["original_context_sha256"]:
        raise PermissionError("Original context mismatch")
    if corrective_context is not None:
        task=encode_development_context(corrective_context)
        corrected=json.loads(task)
        if (corrected.get("correction",{}).get("request_sha256")!=claimed
                or corrected["receipt_sha256"]!=row[4]):
            raise PermissionError("Corrective context identity mismatch")
    quote=preview_task(task,openai_max_output_tokens=OPENAI_OUTPUT_TOKENS)
    if quote.total_reservation_usd>Decimal("0.05"):
        raise PermissionError("USD reservation exceeds correction ceiling")
    path=Path(gbp_budget_db)
    verify_executor_ledger(str(path),"budget")
    day=now.astimezone(timezone.utc).date().isoformat()
    provider_job="swayzprovider"+now.astimezone(timezone.utc).strftime("%Y%m%d")+"c"+child_job[6:]
    provider_ids=[provider_job+"-openai",provider_job+"-anthropic"]
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='correction_budget_claims'").fetchone():
            if db.execute("SELECT 1 FROM correction_budget_claims WHERE child_job=? OR request_sha256=? OR receipt_sha256=?",(child_job,claimed,row[4])).fetchone():
                raise PermissionError("Correction approval already consumed")
        if db.execute("SELECT 1 FROM gbp_reservations WHERE request_id IN (?,?)",provider_ids).fetchone():
            raise PermissionError("Correction provider identity already reserved")
        rows=db.execute("SELECT reserved_gbp,status,actual_gbp FROM gbp_reservations WHERE day_utc=?",(day,)).fetchall()
        used=Decimal("0")
        for held,status,actual in rows:
            reserve=Decimal(held)
            amount=reserve if actual is None else Decimal(actual)
            if (not reserve.is_finite() or reserve<=0 or not amount.is_finite()
                    or amount<0 or amount>reserve or
                    (status,actual is None) not in (("reserved",True),("settled",False))):
                raise PermissionError("Invalid shared budget record")
            used+=amount
    required=quote.total_reservation_usd*approved_fx
    if used+required>Decimal("5.00"):
        raise PermissionError("Shared daily GBP budget exhausted")
    return {"child_job":child_job,"request_sha256":claimed,
            "estimated_reservation_usd":str(quote.total_reservation_usd),
            "estimated_reservation_gbp":str(required),"daily_used_gbp":str(used),
            "state":"preflight_only","reservation_created":False,
            "execution_authorised":False,"provider_calls":0}
