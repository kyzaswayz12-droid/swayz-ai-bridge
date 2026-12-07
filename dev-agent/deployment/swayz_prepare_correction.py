"""Root-only correction planning and separately gated one-shot grant admission."""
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
ACTIVATION=Path("/etc/swayz-collaboration/correction-activation.json")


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
    private_file(ROOT/"budget.sqlite3",64*1024*1024)
    evidence=verify_eligibility(**args,now=now,gbp_budget_db=str(ROOT/"budget.sqlite3"))
    original_context=resolve_original_context(parent,context,manifest)
    original_digest=hashlib.sha256(encode_development_context(original_context).encode("ascii")).hexdigest()
    if (review["adjudication"]["failed_proposal_sha256"]!=proposal["proposal_sha256"]
            or review["adjudication"]["original_context_sha256"]!=original_digest):
        raise PermissionError("Adjudication not bound to protected inputs")
    return evidence,original_context,proposal,args


def resolve_original_context(parent,context,manifest):
    """For a corrective predecessor, recover the original root task, never
    recursively embed the previous correction prompt."""
    if "correction" not in context:
        if not manifest["provider_job"].startswith("swayzprovider") or manifest["provider_job"][21:22]!="s":
            raise PermissionError("Ordinary predecessor identity required")
        return context
    private_file(PLANS,16*1024*1024)
    with closing(sqlite3.connect(PLANS.as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        row=db.execute("""SELECT p.root_job,r.document,r.request_sha256,a.receipt_sha256
            FROM correction_plans p JOIN correction_requests r ON p.child_job=r.child_job
            JOIN correction_receipts a ON a.child_job=r.child_job AND a.request_sha256=r.request_sha256
            WHERE p.child_job=?""",(parent,)).fetchone()
    if row is None:
        raise PermissionError("Missing corrective predecessor lineage")
    root,raw,fingerprint,receipt=row
    request=json.loads(raw)
    if (not JOB.fullmatch(root) or root==parent or request["root_job"]!=root
            or request["child_job"]!=parent or request["request_sha256"]!=fingerprint
            or digest({k:v for k,v in request.items() if k!="request_sha256"})!=fingerprint
            or context["correction"]["request_sha256"]!=fingerprint
            or context["receipt_sha256"]!=receipt):
        raise PermissionError("Corrective predecessor lineage mismatch")
    original=read_document(METADATA/(root+".context.json"))
    root_manifest=read_document(METADATA/(root+".manifest.json"))
    original_hash=hashlib.sha256(encode_development_context(original).encode("ascii")).hexdigest()
    if ("correction" in original or original_hash!=request["original_context_sha256"]
            or original_hash!=root_manifest["development_context_sha256"]
            or any(original[k]!=context[k] for k in ("description","source_files","editable_files"))):
        raise PermissionError("Original root context mismatch")
    return original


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
        receipt=ledger.db.execute("SELECT signed_request FROM correction_receipts WHERE child_job=?",(child,)).fetchone()
        raw=json.loads(receipt[0])
        prepared["expires_at"]=min(raw["timestamp"]+60,int(raw["event_ts"].split(".")[0])+120)
        prepared["request"]=request
        prepared["original_context"]=context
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


def require_activation(child,request_sha256,policy,now):
    """Separate root-owned, expiring, exact-job activation; absent means denied."""
    from deployment.swayz_dispatch_slack_provider import read_policy
    from agent.protected_admission_writer import require_engaged_stop
    from agent.slack_offline_permit import assert_slack_armed
    if os.geteuid()!=0 or read_policy()!=policy:
        raise PermissionError("Root controlled correction policy required")
    if not os.path.lexists(ACTIVATION):
        raise PermissionError("Production correction admission not activated")
    gate=read_document(ACTIVATION,4096)
    current=int(now.timestamp())
    if (set(gate)!={"child_job","request_sha256","stop_generation","expires_at","mode"}
            or gate["mode"]!="supervised_once"
            or gate["child_job"]!=child or gate["request_sha256"]!=request_sha256
            or type(gate["stop_generation"]) is not int
            or gate["stop_generation"]!=policy["stop_generation"]
            or type(gate["expires_at"]) is not int or not 0<=gate["expires_at"]-current<=120):
        raise PermissionError("Correction activation mismatch or expired")
    require_engaged_stop()
    assert_slack_armed(str(ROOT.parent/"swayzcontrol/state/stop.db"),policy["stop_generation"])
    return gate


def admit_approved(child,*,policy,inbox,now,expected):
    """Only called from the locked one-shot dispatcher; does not call providers."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    from agent.gbp_budget import GBPBudget
    from agent.split_provider_transport import publish_split_grant
    from deployment.swayz_provider_grant_operator import KEY,PUB,ROOT_GRANTS,INBOX
    require_activation(child,expected["request_sha256"],policy,now)
    prepared=_prepare_approved(child,policy=policy,inbox=inbox,now=now)
    for field in ("child_job","provider_job","request_sha256","receipt_sha256","context_sha256",
                  "context","openai_usd","claude_usd","gbp_per_usd","expires_at"):
        if prepared[field]!=expected[field]:
            raise PermissionError("Correction admission inputs changed")
    def guard():
        current=datetime.now(timezone.utc)
        require_activation(child,prepared["request_sha256"],policy,current)
        if int(current.timestamp())>prepared["expires_at"]:
            raise PermissionError("Correction approval expired")
    private=Ed25519PrivateKey.from_private_bytes(private_file(KEY,32))
    public=private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    info=PUB.stat()
    import grp
    if (PUB.resolve()!=PUB or not PUB.is_file() or info.st_uid!=0
            or info.st_gid!=grp.getgrnam("swayzdev").gr_gid
            or info.st_mode&0o777!=0o640 or PUB.read_bytes()!=public):
        raise PermissionError("Pinned provider public key mismatch")
    grant_directory=Path(ROOT_GRANTS)
    for p in (grant_directory,*grant_directory.parents):
        if p.resolve()!=p or not p.is_dir() or p.stat().st_uid!=0 or p.stat().st_mode&0o022:
            raise PermissionError("Unprotected grant directory")
    if grant_directory.stat().st_mode&0o077:
        raise PermissionError("Private grant directory required")
    guard()
    budget=GBPBudget(str(ROOT/"budget.sqlite3"))
    try:
        issued=_reserve_and_sign(prepared,budget=budget,base_sha=prepared["request"]["base_sha"],
            signing_key=private,now=now,output_directory=ROOT_GRANTS,require_stop_engaged=guard)
        return publish_split_grant(source=issued["path"],inbox=INBOX,
            job_id=prepared["provider_job"],worker_group="swayzdev",require_stop_engaged=guard)
    finally:
        budget.close()
