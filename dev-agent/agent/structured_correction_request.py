"""Offline correction request preparation, not an execution or approval authority.

Caller must independently authenticate original context, failed proposal and
terminal evidence. This module never promotes diagnostic hints into verified
failures, calls providers, or issues approvals.
"""
import hashlib
import json
import re

from .correction_policy import classify, TerminalEvidence, JOB
from .development_provider_context import encode_development_context
from .development_lesson_memory import COMMIT, HEX


def prepare_correction_request(ledger, *, evidence, child_job, base_sha,
                               original_context, failed_proposal_sha256):
    if not isinstance(evidence, TerminalEvidence):
        raise ValueError("Terminal evidence required")
    if classify(evidence) != "eligible_for_planning":
        raise PermissionError("Verified eligible failure required")
    if not isinstance(child_job,str) or not JOB.fullmatch(child_job):
        raise ValueError("Fresh child job required")
    if not isinstance(base_sha,str) or not COMMIT.fullmatch(base_sha):
        raise ValueError("Pinned base required")
    if not isinstance(failed_proposal_sha256,str) or not HEX.fullmatch(failed_proposal_sha256):
        raise ValueError("Failed proposal digest required")
    encoded = encode_development_context(original_context)
    context = json.loads(encoded)
    # Validate all supplied fields before consuming a planning slot.
    ledger.db.execute("""CREATE TABLE IF NOT EXISTS correction_requests(
        child_job TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL UNIQUE, document TEXT NOT NULL)""")
    def persist(db, plan):
        request = {
            "schema_version":1,
            "root_job":plan["root_job"],"parent_job":plan["parent_job"],
            "child_job":plan["child_job"],"attempt":plan["attempt"],
            "max_attempts":plan["max_attempts"],
            "reservation_usd":plan["reservation_usd"],
            "base_sha":base_sha,
            "original_context_sha256":hashlib.sha256(encoded.encode("ascii")).hexdigest(),
            "original_task_sha256":hashlib.sha256(context["description"].encode("utf-8")).hexdigest(),
            "original_receipt_sha256":context["receipt_sha256"],
            "editable_files":context["editable_files"],
            "failed_proposal_sha256":failed_proposal_sha256,
            "failure_evidence_sha256":evidence.evidence_sha256,
            "failure_category":evidence.category,
            "review_check":"check_assertion_and_interacting_conditions",
            "state":"awaiting_fresh_approval",
            "provenance":"caller_supplied_requires_independent_authentication",
            "execution_authorised":False,"provider_calls":0,
        }
        canonical=json.dumps(request,sort_keys=True,separators=(",",":"),ensure_ascii=True)
        result = {**request,"request_sha256":hashlib.sha256(canonical.encode("ascii")).hexdigest()}
        db.execute("INSERT INTO correction_requests VALUES(?,?,?)", (result["child_job"],result["request_sha256"],json.dumps(result,sort_keys=True,separators=(",",":"),ensure_ascii=True)))
        return result
    return ledger.plan(evidence,child_job,persist_request=persist,predecessor_context={
        "base_sha":base_sha,"original_context_sha256":hashlib.sha256(encoded.encode("ascii")).hexdigest(),
        "failed_proposal_sha256":failed_proposal_sha256})
