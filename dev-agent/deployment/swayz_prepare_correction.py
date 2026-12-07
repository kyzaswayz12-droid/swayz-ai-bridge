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
