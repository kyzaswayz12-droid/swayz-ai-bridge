"""Offline correction planning only; no dispatch, approval issuance or provider calls.

The caller must supply independently verified terminal evidence. This module
does not authenticate Slack, verify executor attestations or authorise spending.
Its ledger counts proposed correction slots, including abandoned slots, so a
crash cannot silently restore a consumed slot.
"""
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal

MAX_CORRECTIONS = 3
RESERVATION_USD = Decimal("0.05")
JOB = re.compile(r"slack-[a-f0-9]{24}")
DIGEST = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class TerminalEvidence:
    job_id: str
    evidence_sha256: str
    category: str
    cleanup_verified: bool
    security_verified: bool
    budget_reconciled: bool


def classify(evidence):
    """Unknown or unverified evidence is never eligible for correction."""
    if not JOB.fullmatch(evidence.job_id) or not DIGEST.fullmatch(evidence.evidence_sha256):
        raise ValueError("Invalid evidence identity")
    if evidence.security_verified is not True:
        return "blocked_security"
    if evidence.cleanup_verified is not True:
        return "blocked_cleanup"
    if evidence.budget_reconciled is not True:
        return "blocked_budget"
    if evidence.category != "test_assertion_failure":
        return "manual_review"
    return "eligible_for_planning"


class CorrectionLedger:
    """Private planning ledger; not an execution or billing authority."""
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS correction_plans(
            root_job TEXT NOT NULL, attempt INTEGER NOT NULL CHECK(attempt BETWEEN 1 AND 3),
            parent_job TEXT NOT NULL UNIQUE, child_job TEXT NOT NULL UNIQUE,
            evidence_sha256 TEXT NOT NULL, reservation_usd TEXT NOT NULL CHECK(reservation_usd='0.05'),
            PRIMARY KEY(root_job, attempt), CHECK(parent_job<>child_job))""")

    def close(self):
        self.db.close()

    def plan(self, evidence, child_job, *, persist_request=None):
        """Consume a slot, never an approval. Child execution needs separate authority."""
        if classify(evidence) != "eligible_for_planning":
            raise PermissionError("Correction evidence is not eligible")
        parent = evidence.job_id
        if not JOB.fullmatch(child_job) or child_job == parent:
            raise ValueError("Fresh child identity required")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM correction_plans WHERE parent_job=? OR child_job=? OR root_job=?",
                               (parent, child_job, child_job)).fetchone():
                raise PermissionError("Identity already used")
            if self.db.execute("SELECT 1 FROM correction_plans WHERE parent_job=?", (child_job,)).fetchone():
                raise PermissionError("Child is already a parent")
            prior = self.db.execute("SELECT root_job,attempt FROM correction_plans WHERE child_job=?", (parent,)).fetchone()
            root, attempt = (prior[0], prior[1]+1) if prior else (parent, 1)
            if attempt > MAX_CORRECTIONS:
                raise PermissionError("Correction limit reached")
            self.db.execute("INSERT INTO correction_plans VALUES(?,?,?,?,?,?)",
                            (root,attempt,parent,child_job,evidence.evidence_sha256,str(RESERVATION_USD)))
            plan = {"root_job":root,"parent_job":parent,"child_job":child_job,
                    "attempt":attempt,"max_attempts":MAX_CORRECTIONS,
                    "reservation_usd":str(RESERVATION_USD),
                    "state":"awaiting_fresh_approval","execution_authorised":False,
                    "provider_calls":0}
            result = persist_request(self.db, plan) if persist_request is not None else plan
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return result
