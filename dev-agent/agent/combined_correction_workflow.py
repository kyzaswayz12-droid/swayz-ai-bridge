"""Combined offline planning and accounting, not a production dispatch path.

This facade checks stored lineage and requires a reported failed predecessor
for subsequent planning. No caller-reported evidence becomes authenticated
by passing these checks. The existing execution and budget authorities are
not invoked. Production integration must independently verify all evidence,
protect the database, authenticate approvals and serialize admission.
"""
import hashlib
import json

from .correction_policy import TerminalEvidence, classify
from .structured_correction_request import prepare_correction_request
from .development_provider_context import encode_development_context
from .signed_correction_approval import accept_receipt
from .correction_outcomes import record_outcome, outcome_metrics


class OfflineCorrectionWorkflow:
    def __init__(self, ledger):
        self.ledger = ledger

    def prepare(self, *, evidence, child_job, base_sha, original_context,
                failed_proposal_sha256):
        if not isinstance(evidence, TerminalEvidence):
            raise ValueError("Terminal evidence required")
        if classify(evidence) != "eligible_for_planning":
            raise PermissionError("Correction planning is blocked")
        encoded = encode_development_context(original_context)
        context_digest = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        db = self.ledger.db
        previous = db.execute(
            "SELECT root_job,attempt FROM correction_plans WHERE child_job=?",
            (evidence.job_id,)).fetchone()
        if previous is not None:
            # Missing tables or incomplete records fail closed. An observed
            # pass or blocked result is never a reason to continue a chain.
            tables = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"correction_requests", "correction_receipts",
                    "correction_outcomes"} <= tables:
                raise PermissionError("Missing predecessor records")
            row = db.execute("""
                SELECT r.document,o.document,r.request_sha256,a.receipt_sha256,
                       o.outcome_sha256
                FROM correction_requests r JOIN correction_outcomes o
                ON r.child_job=o.child_job JOIN correction_receipts a
                ON a.child_job=r.child_job AND a.request_sha256=r.request_sha256
                WHERE r.child_job=?""", (evidence.job_id,)).fetchone()
            if row is None:
                raise PermissionError("Predecessor outcome required")
            request, outcome = json.loads(row[0]), json.loads(row[1])
            request_hash = request.pop("request_sha256")
            def digest(document):
                return hashlib.sha256(json.dumps(document, sort_keys=True,
                    separators=(",",":"), ensure_ascii=True).encode("ascii")).hexdigest()
            if (request_hash != row[2] or digest(request) != row[2]
                    or digest(outcome) != row[4]
                    or request["child_job"] != evidence.job_id
                    or outcome["child_job"] != evidence.job_id
                    or outcome["request_sha256"] != row[2]
                    or outcome["receipt_sha256"] != row[3]
                    or (request["root_job"],request["attempt"]) != previous
                    or (outcome["root_job"],outcome["attempt"]) != previous
                    or request["base_sha"] != base_sha
                    or request["original_context_sha256"] != context_digest
                    or outcome["state"] != "failed"
                    or outcome["cleanup_verified"] is not True
                    or outcome["execution_evidence_sha256"] != evidence.evidence_sha256
                    or outcome["corrected_proposal_sha256"] != failed_proposal_sha256):
                raise PermissionError("Predecessor lineage or outcome mismatch")
        return prepare_correction_request(self.ledger, evidence=evidence,
            child_job=child_job, base_sha=base_sha, original_context=original_context,
            failed_proposal_sha256=failed_proposal_sha256)

    def accept(self, raw, signature, *, key, owner, channel, now):
        return accept_receipt(self.ledger,raw,signature,key=key,owner=owner,
                              channel=channel,now=now)

    def observe(self, outcome):
        return record_outcome(self.ledger,outcome)

    def metrics(self):
        return outcome_metrics(self.ledger)
