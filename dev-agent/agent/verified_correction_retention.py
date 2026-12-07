"""Offline verification and retention of tested correction candidates.

This checks cryptographic and content bindings, not semantic correctness.
Caller must obtain original context, baseline, signed receipt and executor
request from trusted protected sources. No automatic reuse or execution.
"""
import hashlib
import json
from .change_plan import validate_change_plan
from .development_provider_context import encode_development_context, validate_development_proposal
from .executor_terminal_evidence import verify_terminal
from .signed_handoff import verify_manifest_job
from .correction_policy import JOB


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),
                                    ensure_ascii=True).encode("ascii")).hexdigest()


def verify_tested_outcome(*, request, original_context, corrective_context, proposal,
                     baseline, manifest, executor_request, terminal_envelope,
                     executor_key, receipt_sha256):
    if request["request_sha256"] != digest({k:v for k,v in request.items() if k!="request_sha256"}):
        raise PermissionError("Correction request integrity mismatch")
    child=request["child_job"]
    if not isinstance(child,str) or not JOB.fullmatch(child):
        raise ValueError("Invalid correction job")
    original=json.loads(encode_development_context(original_context))
    corrected=json.loads(encode_development_context(corrective_context))
    if (digest(original)!=request["original_context_sha256"]
            or corrected["description"]!=original["description"]
            or corrected["source_files"]!=original["source_files"]
            or corrected["editable_files"]!=original["editable_files"]
            or corrected["receipt_sha256"]!=receipt_sha256
            or corrected.get("correction",{}).get("request_sha256")!=request["request_sha256"]
            or corrected["correction"]["failed_proposal_sha256"]!=request["failed_proposal_sha256"]
            or corrected["correction"]["failure_evidence_sha256"]!=request["failure_evidence_sha256"]):
        raise PermissionError("Corrective context mismatch")
    proposal_hash=digest({k:v for k,v in proposal.items() if k!="proposal_sha256"})
    if proposal_hash==request["failed_proposal_sha256"]:
        raise PermissionError("Unchanged proposal identity")
    plan=validate_change_plan(json.dumps(proposal),approved_base_sha=request["base_sha"],
                              approved_proposal_sha256=proposal_hash)
    validate_development_proposal(plan,encode_development_context(corrected))
    if not isinstance(baseline,dict) or any(not isinstance(v,bytes) for v in baseline.values()):
        raise ValueError("Pinned baseline required")
    if any(baseline.get(p)!=v.encode("utf-8") for p,v in original["source_files"].items()):
        raise PermissionError("Baseline differs from original context")
    changes={c.path:c.content.encode("utf-8") for c in plan.changes}
    if all(baseline.get(p)==v for p,v in changes.items()):
        raise PermissionError("No effective correction")
    expected={p:hashlib.sha256(v).hexdigest() for p,v in {**baseline,**changes}.items()}
    if (manifest["proposal_sha256"]!=proposal_hash
            or manifest["development_context_sha256"]!=digest(corrected)
            or manifest["expected_hashes"]!=expected):
        raise PermissionError("Reviewed manifest mismatch")
    if (executor_request["job_id"]!=child or executor_request["expected_commit_sha"]!=request["base_sha"]
            or executor_request["expected_manifest"]!=digest(manifest)
            or executor_request["expected_hashes"]!=expected
            or executor_request.get("scoped") is not True
            or executor_request.get("provider")!="none" or executor_request.get("request_id") is not None):
        raise PermissionError("Executor request mismatch")
    signed=verify_manifest_job(bytes.fromhex(executor_request["raw_hex"]),
        executor_request["signature"],executor_key,digest(manifest))
    if (signed.job_id!=child or signed.commit_sha!=request["base_sha"]
            or signed.repository!="kyzaswayz12-droid/swayz-ai-bridge" or signed.suite!="python-unittest"):
        raise PermissionError("Signed executor identity mismatch")
    terminal=verify_terminal(terminal_envelope,executor_key,job_id=child,
        manifest_sha256=digest(manifest),commit_sha=request["base_sha"],
        image_digest=executor_request["image_digest"],request_sha256=digest(executor_request))
    if terminal["state"] not in ("passed","failed") or not terminal["cleanup_verified"] or not terminal["docker_executed"]:
        raise PermissionError("Authenticated completed execution required")
    return {"child_job":child,"request_sha256":request["request_sha256"],
            "receipt_sha256":receipt_sha256,"proposal_sha256":proposal_hash,
            "manifest_sha256":digest(manifest),"terminal_sha256":digest(terminal_envelope),
            "base_sha":request["base_sha"],"state":"authenticated_test_pass_candidate" if terminal["state"]=="passed" else "authenticated_test_failure",
            "semantic_fix_verified":False,"reuse_authorised":False,"execution_authorised":False}


def verify_candidate(**inputs):
    result=verify_tested_outcome(**inputs)
    if result["state"]!="authenticated_test_pass_candidate":
        raise PermissionError("Authenticated successful execution required")
    return result


def retain_candidate(ledger, **inputs):
    candidate=verify_candidate(**inputs)
    db=ledger.db
    db.execute("""CREATE TABLE IF NOT EXISTS tested_correction_candidates(
        child_job TEXT PRIMARY KEY, candidate_sha256 TEXT NOT NULL UNIQUE, document TEXT NOT NULL)""")
    db.execute("BEGIN IMMEDIATE")
    try:
        row=db.execute("""SELECT r.request_sha256,a.receipt_sha256
          FROM correction_requests r JOIN correction_receipts a ON r.child_job=a.child_job
          AND r.request_sha256=a.request_sha256 WHERE r.child_job=?""",(candidate["child_job"],)).fetchone()
        if row!=(candidate["request_sha256"],candidate["receipt_sha256"]):
            raise PermissionError("Stored correction receipt mismatch")
        values=(candidate["child_job"],digest(candidate),json.dumps(candidate,sort_keys=True,
                separators=(",",":"),ensure_ascii=True))
        previous=db.execute("SELECT * FROM tested_correction_candidates WHERE child_job=?",
                            (candidate["child_job"],)).fetchone()
        if previous is not None and previous!=values:
            raise PermissionError("Conflicting retained candidate")
        if previous is None:
            db.execute("INSERT INTO tested_correction_candidates VALUES(?,?,?)",values)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {**candidate,"observation_added":previous is None}
