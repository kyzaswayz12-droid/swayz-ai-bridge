"""Offline admission preparation; no provider grant, publication or dispatch.

The paired reservation primitive is tested against disposable ledgers.
Production admission remains blocked pending trusted failure adjudication,
billing reconciliation and the operational dispatcher.
"""
import hashlib
import json
from datetime import timezone
from decimal import Decimal
from .correction_budget_preflight import preflight
from .corrective_provider_context import build_context
from .development_provider_context import encode_development_context
from .collaboration_cost_preview import preview_task
from .split_provider_authority import OPENAI_OUTPUT_TOKENS


def prepare_reservation(ledger,*,child_job,key,owner,channel,now,original_context,
                        failed_proposal,stop_generation,gbp_budget_db,approved_fx):
    checked=preflight(ledger,child_job=child_job,key=key,owner=owner,channel=channel,
        now=now,original_context=original_context,gbp_budget_db=gbp_budget_db,
        approved_fx=approved_fx)
    row=ledger.db.execute("""SELECT r.document,a.receipt_sha256,a.signed_request
        FROM correction_requests r JOIN correction_receipts a
        ON r.child_job=a.child_job AND r.request_sha256=a.request_sha256
        WHERE r.child_job=?""",(child_job,)).fetchone()
    if row is None:
        raise PermissionError("Approval unavailable")
    request=json.loads(row[0])
    if request["request_sha256"]!=checked["request_sha256"] or hashlib.sha256(row[2]).hexdigest()!=row[1]:
        raise PermissionError("Approval identity changed")
    result=build_context(request,original_context,failed_proposal,
                         receipt_sha256=row[1],stop_generation=stop_generation)
    preflight(ledger,child_job=child_job,key=key,owner=owner,channel=channel,
        now=now,original_context=original_context,gbp_budget_db=gbp_budget_db,
        approved_fx=approved_fx,corrective_context=result["context"])
    quote=preview_task(encode_development_context(result["context"]),
                       openai_max_output_tokens=OPENAI_OUTPUT_TOKENS)
    if quote.total_reservation_usd>Decimal("0.05"):
        raise PermissionError("Correction exceeds USD ceiling")
    # Deterministic provider identity matches the reviewed snapshot grammar.
    provider_job="swayzprovider"+now.astimezone(timezone.utc).strftime("%Y%m%d")+"c"+child_job[6:]
    return {"child_job":child_job,"provider_job":provider_job,
            "request_sha256":request["request_sha256"],"receipt_sha256":row[1],
            "context_sha256":result["context_sha256"],"openai_usd":quote.openai_reservation_usd,
            "claude_usd":quote.claude_reservation_usd,"gbp_per_usd":approved_fx,"now":now,
            "context":result["context"],"state":"prepared_not_admitted",
            "execution_authorised":False,"provider_calls":0}


def admit_production(*args,**kwargs):
    """Deliberately fail closed until the trusted dispatcher is integrated."""
    raise PermissionError("Correction admission disabled: independently verified predecessor and dispatcher required")
