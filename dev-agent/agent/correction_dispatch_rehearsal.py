"""Explicit offline integration rehearsal. Never uses real provider transport.

All writes target disposable test ledgers supplied by the test harness. This
module is not imported by the live dispatcher. No production grant or
execution authority is created, even after a successful rehearsal.
"""
import hashlib
import json
from .correction_financial_admission import prepare_reservation
from .gbp_budget import GBPBudget
from .change_plan import validate_change_plan
from .development_provider_context import encode_development_context, validate_development_proposal
from .review_validation import validate_review
from .correction_outcomes import CorrectionOutcome, record_outcome
from .authenticated_failure_record import collect_failure


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()


def rehearse(ledger, *, child_job, key, owner, channel, now, original_context,
             failed_proposal, stop_generation, gbp_budget_db, approved_fx,
             simulated_proposal, simulated_review, terminal_envelope,
             executor_key, execution_identity, journal_record):
    """Exercise existing contracts with fixtures, never call network or Docker."""
    prepared=prepare_reservation(ledger,child_job=child_job,key=key,owner=owner,
        channel=channel,now=now,original_context=original_context,
        failed_proposal=failed_proposal,stop_generation=stop_generation,
        gbp_budget_db=gbp_budget_db,approved_fx=approved_fx)
    budget=GBPBudget(str(gbp_budget_db))
    try:
        hold=budget.reserve_correction_pair(**{k:prepared[k] for k in (
            "provider_job","child_job","request_sha256","receipt_sha256",
            "context_sha256","openai_usd","claude_usd","gbp_per_usd","now")})
    finally:
        budget.close()
    # The committed hold is permanent. Any later failure is not replayable.
    proposal_hash=digest({k:v for k,v in simulated_proposal.items() if k!="proposal_sha256"})
    proposal={**simulated_proposal,"proposal_sha256":proposal_hash}
    plan=validate_change_plan(json.dumps(proposal),approved_base_sha=failed_proposal["base_sha"],
                              approved_proposal_sha256=proposal_hash)
    validate_development_proposal(plan,encode_development_context(prepared["context"]))
    previous={c["path"]:c["content"] for c in failed_proposal["changes"]}
    if previous=={c.path:c.content for c in plan.changes}:
        raise PermissionError("No substantive correction")
    review=validate_review(json.dumps(simulated_review),proposal_hash)
    if not review.approved:
        return {"state":"review_rejected","simulated":True,"provider_calls":0,
                "execution_authorised":False}
    if execution_identity["job_id"]!=child_job or execution_identity["commit_sha"]!=plan.base_sha:
        raise PermissionError("Execution identity mismatch")
    evidence=collect_failure(terminal_envelope,executor_key,identity=execution_identity,
                             journal_record=journal_record)
    if not evidence["diagnostic_output_authenticated"]:
        raise PermissionError("Authenticated diagnostic output required")
    outcome=record_outcome(ledger,CorrectionOutcome(child_job,prepared["request_sha256"],
        prepared["receipt_sha256"],proposal_hash,evidence["terminal_sha256"],
        evidence["state"],evidence["exit_code"],evidence["cleanup_verified"]))
    return {"state":outcome["state"],"simulated":True,"provider_calls":0,
            "execution_authorised":False,"reservation_state":hold["state"],
            "verified_fix":False,"cleanup_verified":evidence["cleanup_verified"]}
