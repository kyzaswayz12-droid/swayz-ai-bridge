"""Offline correction outcome accounting, never an execution authority.

Caller-supplied attestations are not independently authenticated here.
Even a reported pass is not a verified reusable fix. A future trusted
executor integration must authenticate the receipt, snapshot and test result.
"""
import hashlib
import json
from dataclasses import dataclass, asdict

from .correction_policy import JOB, DIGEST


@dataclass(frozen=True)
class CorrectionOutcome:
    child_job: str
    request_sha256: str
    receipt_sha256: str
    corrected_proposal_sha256: str
    execution_evidence_sha256: str
    state: str
    exit_code: int | None
    cleanup_verified: bool


def record_outcome(ledger, outcome):
    if not isinstance(outcome, CorrectionOutcome):
        raise ValueError("Correction outcome required")
    o = outcome
    if not isinstance(o.child_job, str) or not JOB.fullmatch(o.child_job):
        raise ValueError("Invalid correction identity")
    for digest in (o.request_sha256, o.receipt_sha256, o.corrected_proposal_sha256,
                   o.execution_evidence_sha256):
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("Invalid evidence digest")
    if type(o.cleanup_verified) is not bool:
        raise ValueError("Explicit cleanup result required")
    if o.state == "passed":
        valid = type(o.exit_code) is int and o.exit_code == 0 and o.cleanup_verified
    elif o.state == "failed":
        valid = type(o.exit_code) is int and 0 < o.exit_code <= 255 and o.cleanup_verified
    elif o.state == "blocked":
        valid = o.exit_code is None or (type(o.exit_code) is int and 0 <= o.exit_code <= 255)
    else:
        valid = False
    if not valid:
        raise ValueError("Inconsistent terminal outcome")
    db = ledger.db
    db.execute("""CREATE TABLE IF NOT EXISTS correction_outcomes(
        child_job TEXT PRIMARY KEY, outcome_sha256 TEXT NOT NULL UNIQUE,
        evidence_sha256 TEXT NOT NULL UNIQUE, document TEXT NOT NULL)""")
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("""SELECT r.request_sha256,r.document,a.receipt_sha256,p.root_job,p.attempt
            FROM correction_requests r JOIN correction_receipts a ON a.child_job=r.child_job
            JOIN correction_plans p ON p.child_job=r.child_job
            WHERE r.child_job=? AND a.request_sha256=r.request_sha256""",(o.child_job,)).fetchone()
        if row is None or (row[0],row[2]) != (o.request_sha256,o.receipt_sha256):
            raise PermissionError("Outcome is not bound to a recorded receipt")
        request = json.loads(row[1])
        claimed = request.pop("request_sha256")
        actual = hashlib.sha256(json.dumps(request,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()
        if claimed != actual or actual != row[0] or request["child_job"] != o.child_job or (request["root_job"],request["attempt"]) != row[3:]:
            raise PermissionError("Correction request integrity failure")
        if o.corrected_proposal_sha256 == request["failed_proposal_sha256"] or o.execution_evidence_sha256 == request["failure_evidence_sha256"]:
            raise PermissionError("Fresh correction evidence required")
        document = {**asdict(o),"root_job":row[3],"attempt":row[4],
                    "provenance":"caller_reported_not_authenticated",
                    "verified_fix":False,"reuse_authorised":False}
        encoded = json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True)
        digest = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        values = (o.child_job,digest,o.execution_evidence_sha256,encoded)
        previous = db.execute("SELECT * FROM correction_outcomes WHERE child_job=? OR evidence_sha256=?",
                              (o.child_job,o.execution_evidence_sha256)).fetchall()
        if previous and previous != [values]:
            raise PermissionError("Conflicting terminal outcome")
        if not previous:
            db.execute("INSERT INTO correction_outcomes VALUES(?,?,?,?)",values)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {**document,"outcome_sha256":digest,"observation_added":not previous}


def outcome_metrics(ledger):
    """Report observations, not verified success or actual billed cost."""
    counts = {"passed":0,"failed":0,"blocked":0}
    db = ledger.db
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='correction_outcomes'").fetchone()
    if exists:
        for (raw,) in db.execute("SELECT document FROM correction_outcomes"):
            counts[json.loads(raw)["state"]] += 1
    total = db.execute("SELECT COUNT(*) FROM correction_plans").fetchone()[0]
    return {"planned":total,"reported_passed":counts["passed"],
            "reported_failed":counts["failed"],"reported_blocked":counts["blocked"],
            "without_outcome":total-sum(counts.values()),"verified_fixes":0,
            "reuse_authorised":False}
