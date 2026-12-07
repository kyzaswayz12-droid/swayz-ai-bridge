"""Explicit offline integration rehearsal. Never uses real provider transport.

All writes target disposable test ledgers supplied by the test harness. This
module is not imported by the live dispatcher. No production grant or
execution authority is created, even after a successful rehearsal.
"""
import hashlib
import json
import tempfile
from datetime import timedelta
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .split_provider_authority import consume_split_grant, _canonical, MODELS
from pathlib import Path
from .correction_financial_admission import prepare_reservation
from .gbp_budget import GBPBudget
from .change_plan import validate_change_plan
from .development_provider_context import encode_development_context, validate_development_proposal
from .review_validation import validate_review
from .correction_outcomes import CorrectionOutcome, record_outcome
from .authenticated_failure_record import collect_failure
from .verified_correction_retention import verify_tested_outcome
from .correction_eligibility import verify_eligibility


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()


def rehearse(ledger, *, fixture_root, child_job, key, owner, channel, now, original_context,
             failed_proposal, stop_generation, gbp_budget_db, approved_fx,
             simulated_proposal, simulated_review, terminal_envelope,
             executor_key, execution_identity, journal_record, baseline, manifest, executor_request,
             predecessor):
    """Exercise existing contracts with fixtures, never call network or Docker."""
    root=Path(fixture_root).resolve(strict=True)
    # Require a temporary fixture directory, never the installed budget.
    if root.parent!=Path(tempfile.gettempdir()).resolve() or not root.name.startswith("swayz-rehearsal-"):
        raise PermissionError("Disposable rehearsal directory required")
    budget_path=Path(gbp_budget_db).resolve(strict=True)
    plan_path=Path(ledger.db.execute("PRAGMA database_list").fetchone()[2]).resolve(strict=True)
    if budget_path.parent!=root or plan_path.parent!=root or budget_path.samefile(plan_path):
        raise PermissionError("Separate disposable ledgers required")
    if budget_path.stat().st_nlink!=1 or plan_path.stat().st_nlink!=1:
        raise PermissionError("Linked fixture ledger refused")
    eligibility=verify_eligibility(**{**predecessor,"now":now,"gbp_budget_db":str(budget_path)})
    request=json.loads(ledger.db.execute("SELECT document FROM correction_requests WHERE child_job=?",(child_job,)).fetchone()[0])
    if (request["parent_job"]!=eligibility.job_id
            or request["failure_evidence_sha256"]!=eligibility.evidence_sha256
            or request["failed_proposal_sha256"]!=predecessor["adjudication"]["failed_proposal_sha256"]
            or request["original_context_sha256"]!=predecessor["adjudication"]["original_context_sha256"]
            or request["base_sha"]!=predecessor["adjudication"]["base_sha"]):
        raise PermissionError("Adjudicated predecessor differs from correction plan")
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
    # Exercise the actual one-use grant consumer, with an ephemeral key that
    # cannot be trusted by the installed provider worker. Never publish it.
    signer=Ed25519PrivateKey.generate()
    payload={"version":2,"purpose":"swayz-provider-only-proposal",
             "job_id":prepared["provider_job"],"base_sha":request["base_sha"],
             "task_sha256":prepared["context_sha256"],"models":list(MODELS),
             "request_ids":hold["request_ids"],"reserved_usd":hold["reserved_usd"],
             "reserved_gbp":hold["reserved_gbp"],"issued_utc":now.isoformat(),
             "expires_utc":(now+timedelta(minutes=10)).isoformat(),
             "docker_authorised":False,"github_writes_authorised":False,
             "live_trading_authorised":False,"retries":0,
             "stop_generation":stop_generation}
    grant=_canonical({"payload":payload,"signature":signer.sign(_canonical(payload)).hex()})
    claims=root/"fixture-claims"
    claims.mkdir(mode=0o700,exist_ok=True)
    credentials=root/"fixture-credentials"
    with credentials.open("x") as stream:
        stream.write("OPENAI_API_KEY=fixture-only\nANTHROPIC_API_KEY=fixture-only\n")
    credentials.chmod(0o600)
    consumed=consume_split_grant(grant_bytes=grant,verification_key=signer.public_key(),
        expected_job_id=prepared["provider_job"],expected_base_sha=request["base_sha"],
        credential_file=credentials,require_stop_engaged=lambda:None,
        claimed_directory=claims,now=now,development_context=prepared["context"])
    if consumed["state"]!="claimed_for_operator_review" or consumed["provider_calls"]!=0:
        raise PermissionError("Fixture grant claim not verified")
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
    if (execution_identity["job_id"]!=child_job or execution_identity["commit_sha"]!=plan.base_sha
            or execution_identity["manifest_sha256"]!=digest(manifest)
            or execution_identity["request_sha256"]!=digest(executor_request)
            or manifest["provider_job"]!=prepared["provider_job"]):
        raise PermissionError("Execution identity mismatch")
    if execution_identity["image_digest"]!=executor_request["image_digest"]:
        raise PermissionError("Execution identity mismatch")
    evidence=collect_failure(terminal_envelope,executor_key,identity=execution_identity,
                             journal_record=journal_record)
    if not evidence["diagnostic_output_authenticated"]:
        raise PermissionError("Authenticated diagnostic output required")
    # Check the exact tested content binding, even for this synthetic run.
    if evidence["state"] in ("passed","failed"):
        request=json.loads(ledger.db.execute("SELECT document FROM correction_requests WHERE child_job=?",(child_job,)).fetchone()[0])
        verify_tested_outcome(request=request,original_context=original_context,
            corrective_context=prepared["context"],proposal=proposal,baseline=baseline,
            manifest=manifest,executor_request=executor_request,terminal_envelope=terminal_envelope,
            executor_key=executor_key,receipt_sha256=prepared["receipt_sha256"])
    outcome=record_outcome(ledger,CorrectionOutcome(child_job,prepared["request_sha256"],
        prepared["receipt_sha256"],proposal_hash,evidence["terminal_sha256"],
        evidence["state"],evidence["exit_code"],evidence["cleanup_verified"]))
    return {"state":outcome["state"],"simulated":True,"provider_calls":0,
            "execution_authorised":False,"reservation_state":hold["state"],
            "verified_fix":False,"fixture_grant_claimed":True,"cleanup_verified":evidence["cleanup_verified"]}
