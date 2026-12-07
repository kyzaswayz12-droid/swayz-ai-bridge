"""Independent operator adjudication, not model-generated failure authority."""
import hashlib
import hmac
import json
import re
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
from contextlib import closing
from .authenticated_failure_record import collect_failure,canonical_digest
from .correction_policy import TerminalEvidence,JOB,DIGEST

DOMAIN=b"SWAYZ-FAILURE-ADJUDICATION-V1\0"


def verify_eligibility(*, envelope,executor_key,identity,journal_record,
                       adjudication,signature,adjudication_key,now,
                       predecessor_provider_job,gbp_budget_db):
    evidence=collect_failure(envelope,executor_key,identity=identity,journal_record=journal_record)
    if (evidence["state"]!="failed" or evidence["cleanup_verified"] is not True
            or evidence["diagnostic_output_authenticated"] is not True
            or evidence["exit_code"]!=1
            or evidence["diagnostic_category"] not in ("possible_assertion_failure","possible_test_exception")):
        raise PermissionError("Failure requires manual investigation")
    if (not isinstance(adjudication_key,bytes) or len(adjudication_key)<32
            or hmac.compare_digest(adjudication_key,executor_key)):
        raise PermissionError("Separate adjudication key required")
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Aware clock required")
    fields={"job_id","terminal_sha256","journal_sha256","failed_proposal_sha256",
            "original_context_sha256","base_sha","provider_job","category","security_reviewed","reviewed_at"}
    if not isinstance(adjudication,dict) or set(adjudication)!=fields:
        raise ValueError("Invalid adjudication schema")
    raw=json.dumps(adjudication,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    if not isinstance(signature,str) or not hmac.compare_digest(hmac.new(adjudication_key,DOMAIN+raw,hashlib.sha256).hexdigest(),signature):
        raise PermissionError("Independent adjudication signature required")
    if (adjudication["job_id"]!=identity["job_id"]
            or not JOB.fullmatch(identity["job_id"])
            or adjudication["terminal_sha256"]!=evidence["terminal_sha256"]
            or adjudication["journal_sha256"]!=evidence["journal_sha256"]
            or adjudication["base_sha"]!=identity["commit_sha"]
            or adjudication["category"]!="test_assertion_failure"
            or evidence["diagnostic_category"]!="possible_assertion_failure"
            or adjudication["security_reviewed"] is not True
            or type(adjudication["reviewed_at"]) is not int
            or not 0<=int(now.timestamp())-adjudication["reviewed_at"]<=900
            or not all(isinstance(adjudication[k],str) and DIGEST.fullmatch(adjudication[k])
                       for k in ("failed_proposal_sha256","original_context_sha256"))
            or adjudication["provider_job"]!=predecessor_provider_job
            or not re.fullmatch(r"swayzprovider[0-9]{8}[sc][a-f0-9]{24}",predecessor_provider_job)
            or predecessor_provider_job[-24:]!=identity["job_id"][-24:]):
        raise PermissionError("Adjudication scope or freshness mismatch")
    path=Path(gbp_budget_db)
    if not path.is_absolute() or path.resolve()!=path or not path.is_file():
        raise PermissionError("Existing budget ledger required")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        rows=db.execute("SELECT request_id,provider,status,reserved_gbp,actual_gbp FROM gbp_reservations WHERE request_id IN (?,?)",
            (predecessor_provider_job+"-openai",predecessor_provider_job+"-anthropic")).fetchall()
        if predecessor_provider_job[21]=="c":
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"correction_budget_claims","correction_billing_reconciliation"}<=tables:
                raise PermissionError("Independent paired reconciliation required")
            paired=db.execute("""SELECT c.provider_job,c.openai_request_id,c.claude_request_id,
                    r.evidence_sha256,r.openai_gbp,r.anthropic_gbp
                FROM correction_budget_claims c JOIN correction_billing_reconciliation r
                ON c.child_job=r.child_job WHERE c.child_job=?""",(identity["job_id"],)).fetchone()
            if (paired is None or paired[:3]!=(predecessor_provider_job,
                    predecessor_provider_job+"-openai",predecessor_provider_job+"-anthropic")
                    or not isinstance(paired[3],str) or not DIGEST.fullmatch(paired[3])
                    or {r[1]:r[4] for r in rows}!={"openai":paired[4],"anthropic":paired[5]}):
                raise PermissionError("Independent paired reconciliation mismatch")
    if len(rows)!=2 or {r[1] for r in rows}!={"openai","anthropic"}:
        raise PermissionError("Predecessor billing incomplete")
    for request_id,provider,status,held,actual in rows:
        if request_id!=predecessor_provider_job+"-"+provider or status!="settled" or actual is None:
            raise PermissionError("Predecessor billing not reconciled")
        reserved,cost=Decimal(held),Decimal(actual)
        if not reserved.is_finite() or not cost.is_finite() or reserved<=0 or not 0<=cost<=reserved:
            raise PermissionError("Invalid settled billing record")
    # The signature authenticates a human adjudication, not automatic semantic proof.
    return TerminalEvidence(identity["job_id"],evidence["terminal_sha256"],
                            "test_assertion_failure",True,True,True)
