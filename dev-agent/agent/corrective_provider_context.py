"""Offline corrective context builder; never admits or executes a job.

Inputs require independent authentication by the future trusted dispatcher.
The failed proposal is data, not a new instruction. No raw test logs are
forwarded. No truncation of original source or failed code is permitted.
"""
import hashlib
import json
from decimal import Decimal

from .change_plan import validate_change_plan
from .development_provider_context import encode_development_context, validate_development_proposal
from .collaboration_cost_preview import preview_task
from .split_provider_authority import OPENAI_OUTPUT_TOKENS


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True)


def build_context(request, original_context, failed_proposal, *, receipt_sha256, stop_generation):
    if not isinstance(request,dict) or not isinstance(failed_proposal,dict):
        raise ValueError("Correction request and failed proposal required")
    original=encode_development_context(original_context)
    if hashlib.sha256(original.encode("ascii")).hexdigest()!=request["original_context_sha256"]:
        raise PermissionError("Original context mismatch")
    if request["state"]!="awaiting_fresh_approval" or request["execution_authorised"] is not False:
        raise PermissionError("Unexpected request state")
    fingerprint=request["request_sha256"]
    if hashlib.sha256(_canonical({k:v for k,v in request.items() if k!="request_sha256"}).encode("ascii")).hexdigest()!=fingerprint:
        raise PermissionError("Request fingerprint mismatch")
    digest=hashlib.sha256(_canonical({k:v for k,v in failed_proposal.items() if k!="proposal_sha256"}).encode("ascii")).hexdigest()
    if digest!=request["failed_proposal_sha256"]:
        raise PermissionError("Failed proposal mismatch")
    plan=validate_change_plan(_canonical(failed_proposal),approved_base_sha=request["base_sha"],
                              approved_proposal_sha256=digest)
    validate_development_proposal(plan,original)
    if request["editable_files"]!=json.loads(original)["editable_files"]:
        raise PermissionError("Original editable scope mismatch")
    context=json.loads(original)
    context["receipt_sha256"]=receipt_sha256
    context["stop_generation"]=stop_generation
    context["correction"]={
        "request_sha256":fingerprint,
        "failed_proposal_sha256":digest,
        "failure_evidence_sha256":request["failure_evidence_sha256"],
        "failure_category":request["failure_category"],
        "failed_files":{c.path:c.content for c in plan.changes},
    }
    encoded=encode_development_context(context)
    quote=preview_task(encoded,openai_max_output_tokens=OPENAI_OUTPUT_TOKENS)
    if quote.total_reservation_usd>Decimal("0.05"):
        raise PermissionError("Corrective context exceeds approved USD ceiling")
    return {"context":json.loads(encoded),"context_sha256":hashlib.sha256(encoded.encode("ascii")).hexdigest(),
            "estimated_reservation_usd":str(quote.total_reservation_usd),
            "execution_authorised":False,"provider_calls":0}
