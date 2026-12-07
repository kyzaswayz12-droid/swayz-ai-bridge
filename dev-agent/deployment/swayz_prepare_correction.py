"""Root-only correction planning; never reserves funds or issues grants."""
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from agent.correction_policy import JOB,CorrectionLedger
from agent.correction_eligibility import verify_eligibility
from agent.structured_correction_request import prepare_correction_request
from agent.verified_correction_retention import digest
from agent.signed_handoff import verify_manifest_job
from agent.development_provider_context import encode_development_context

METADATA=Path("/opt/swayz/activation-stage/reviewed-provider-metadata")
ROOT=Path("/var/lib/swayz-executor")
PLANS=Path("/var/lib/swayz-corrections/plans.db")
ADJUDICATIONS=Path("/var/lib/swayz-corrections/adjudications")
ADJ_KEY=Path("/etc/swayz-collaboration/failure-adjudication.key")
JOURNAL=Path("/var/lib/swayzcontrol/state/journal.db")


def private_file(path,limit):
    if not path.is_absolute() or path.resolve()!=path or not path.is_file():
        raise PermissionError("Protected file required")
    for part in path.parents:
        info=part.stat()
        if info.st_uid!=0 or info.st_mode&0o022:
            raise PermissionError("Unprotected ancestor")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        import stat
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077 or info.st_size>limit:
            raise PermissionError("Unprotected private record")
        raw=stream.read(limit+1)
    if len(raw)>limit:
        raise ValueError("Oversized record")
    return raw


def read_document(path,limit=262144):
    result=json.loads(private_file(path,limit))
    if not isinstance(result,dict):
        raise ValueError("Protected object required")
    return result


def load_predecessor(parent,now):
    if os.geteuid()!=0 or not isinstance(parent,str) or not JOB.fullmatch(parent):
        raise PermissionError("Root operator and valid parent required")
    config=read_document(Path("/etc/swayz/trusted-executor.json"))
    executor_key=private_file(Path(config["signing_key_file"]),4096)
    adjudication_key=private_file(ADJ_KEY,4096)
    manifest=read_document(METADATA/(parent+".manifest.json"))
    context=read_document(METADATA/(parent+".context.json"))
    proposal=read_document(METADATA/(parent+".proposal.json"))
    request=read_document(ROOT/"requests"/(parent+".json"))
    envelope=read_document(ROOT/(parent+".terminal.json"),8192)
    review=read_document(ADJUDICATIONS/(parent+".json"),8192)
    if set(review)!={"adjudication","signature"}:
        raise PermissionError("Invalid independent review")
    identity={"job_id":parent,"manifest_sha256":digest(manifest),
              "commit_sha":proposal["base_sha"],"image_digest":request["image_digest"],
              "request_sha256":digest(request)}
    if (request["job_id"]!=parent or request["expected_manifest"]!=identity["manifest_sha256"]
            or request["expected_commit_sha"]!=identity["commit_sha"]
            or request["expected_hashes"]!=manifest["expected_hashes"]
            or request.get("scoped") is not True or request.get("provider")!="none"
            or request.get("request_id") is not None
            or manifest["proposal_sha256"]!=proposal["proposal_sha256"]
            or proposal["proposal_sha256"]!=digest({k:v for k,v in proposal.items() if k!="proposal_sha256"})
            or manifest["development_context_sha256"]!=hashlib.sha256(encode_development_context(context).encode("ascii")).hexdigest()):
        raise PermissionError("Protected predecessor binding mismatch")
    signed=verify_manifest_job(bytes.fromhex(request["raw_hex"]),request["signature"],executor_key,identity["manifest_sha256"])
    if signed.job_id!=parent or signed.commit_sha!=identity["commit_sha"] or signed.repository!="kyzaswayz12-droid/swayz-ai-bridge" or signed.suite!="python-unittest":
        raise PermissionError("Signed predecessor identity mismatch")
    with closing(sqlite3.connect(JOURNAL.as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        record=db.execute("SELECT state,exit_code,result_excerpt FROM worker_jobs WHERE job_id=?",(parent,)).fetchone()
    args=dict(envelope=envelope,executor_key=executor_key,identity=identity,journal_record=record,
              adjudication=review["adjudication"],signature=review["signature"],
              adjudication_key=adjudication_key,predecessor_provider_job=manifest["provider_job"])
    evidence=verify_eligibility(**args,now=now,gbp_budget_db=str(ROOT/"budget.sqlite3"))
    if (review["adjudication"]["failed_proposal_sha256"]!=proposal["proposal_sha256"]
            or review["adjudication"]["original_context_sha256"]!=manifest["development_context_sha256"]):
        raise PermissionError("Adjudication not bound to protected inputs")
    return evidence,context,proposal,args


def plan(parent,child):
    now=datetime.now(timezone.utc)
    evidence,context,proposal,_=load_predecessor(parent,now)
    private_file(PLANS,16*1024*1024)
    ledger=CorrectionLedger(PLANS)
    try:
        return prepare_correction_request(ledger,evidence=evidence,child_job=child,
            base_sha=proposal["base_sha"],original_context=context,
            failed_proposal_sha256=proposal["proposal_sha256"])
    finally:
        ledger.close()


def _prepare_approved(child,*,policy,inbox,now):
    """Root-side approval transfer and exact quote. No reservation or grant."""
    from agent.correction_receipt_inbox import transfer_receipt
    from agent.correction_financial_admission import prepare_reservation
    from agent.rate_card_loader import load_rate_card
    from agent.reference_rates import reference_rate
    from agent.fx_approval import load_approved_gbp_per_usd
    from agent.split_provider_authority import MODELS
    from agent.protected_admission_writer import require_engaged_stop
    from agent.slack_offline_permit import assert_slack_armed
    if os.geteuid()!=0 or not isinstance(child,str) or not JOB.fullmatch(child):
        raise PermissionError("Root and valid correction required")
    require_engaged_stop()
    assert_slack_armed(str(ROOT.parent/"swayzcontrol/state/stop.db"),policy["stop_generation"])
    private_file(PLANS,16*1024*1024)
    budget=ROOT/"budget.sqlite3"
    private_file(budget,64*1024*1024)
    config=Path("/etc/swayz-collaboration")
    for name,provider,model in (("openai-rate.json","openai",MODELS[0]),("claude-rate.json","anthropic",MODELS[1])):
        path=config/name
        private_file(path,16384)
        if load_rate_card(path,provider,model,today=now.astimezone(timezone.utc).date())!=reference_rate(provider,model):
            raise PermissionError("Rate card mismatch")
    fx_path=config/"fx.json"
    private_file(fx_path,4096)
    fx=load_approved_gbp_per_usd(fx_path,today=now.astimezone(timezone.utc).date())
    key=private_file(Path(policy["control_auth_key"]),4096)
    ledger=CorrectionLedger(PLANS)
    try:
        row=ledger.db.execute("SELECT document FROM correction_requests WHERE child_job=?",(child,)).fetchone()
        if row is None:
            raise PermissionError("Unknown correction")
        request=json.loads(row[0])
        evidence,context,proposal,review=load_predecessor(request["parent_job"],now)
        if (request["failure_evidence_sha256"]!=evidence.evidence_sha256
                or request["failed_proposal_sha256"]!=proposal["proposal_sha256"]
                or request["base_sha"]!=policy["development"]["base_sha"]
                or request["original_context_sha256"]!=review["adjudication"]["original_context_sha256"]):
            raise PermissionError("Correction plan differs from authoritative predecessor")
        receipt_exists=ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='correction_receipts'").fetchone()
        if not receipt_exists or not ledger.db.execute("SELECT 1 FROM correction_receipts WHERE child_job=?",(child,)).fetchone():
            transfer_receipt(inbox,ledger,child_job=child,key=key,owner=policy["owner"],
                             channel=policy["channel"],now=int(now.timestamp()))
        prepared=prepare_reservation(ledger,child_job=child,key=key,owner=policy["owner"],
            channel=policy["channel"],now=now,original_context=context,failed_proposal=proposal,
            stop_generation=policy["stop_generation"],gbp_budget_db=str(budget),approved_fx=fx)
        require_engaged_stop()
        return prepared
    finally:
        ledger.close()


def inspect_approved(child,*,policy,inbox,now):
    prepared=_prepare_approved(child,policy=policy,inbox=inbox,now=now)
    return {"child_job":child,"provider_job":prepared["provider_job"],
            "request_sha256":prepared["request_sha256"],"context_sha256":prepared["context_sha256"],
            "estimated_reservation_usd":str(prepared["openai_usd"]+prepared["claude_usd"]),
            "state":"verified_approval_preflight_only","execution_authorised":False,"provider_calls":0}


def _reserve_and_sign(prepared,*,budget,base_sha,signing_key,now,output_directory,require_stop_engaged):
    """Shared one-shot transaction and signer. No publication or transport."""
    from agent.split_provider_authority import sign_reserved_correction
    require_stop_engaged()
    budget.reserve_correction_pair(**{k:prepared[k] for k in (
        "provider_job","child_job","request_sha256","receipt_sha256","context_sha256",
        "openai_usd","claude_usd","gbp_per_usd","now")})
    return sign_reserved_correction(prepared=prepared,base_sha=base_sha,budget=budget,
        signing_key=signing_key,now=now,output_directory=output_directory,
        require_stop_engaged=require_stop_engaged)


def admit_approved(child,*,policy,inbox,now):
    """Production entrypoint intentionally disabled pending operational acceptance.

    Do not substitute a caller-supplied flag for the owner-approved activation
    gate. A failure after reservation must remain held for reconciliation.
    """
    raise PermissionError("Production correction admission not activated")
