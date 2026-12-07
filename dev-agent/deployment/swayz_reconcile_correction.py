"""Explicit root-only reconciliation of independently reviewed provider charges.

An HMAC authenticates the operator's attestation, not an invoice from the
provider. No network calls, automatic releases, retries or activation.
"""
import hashlib
import hmac
import json
import os
import re
from decimal import Decimal
from pathlib import Path
from datetime import datetime,timezone
from agent.gbp_budget import GBPBudget
from agent.correction_policy import JOB,DIGEST
from deployment.swayz_prepare_correction import private_file,read_document,ROOT

KEY=Path("/etc/swayz-collaboration/billing-adjudication.key")
EVIDENCE=Path("/var/lib/swayz-corrections/billing")
DOMAIN=b"SWAYZ-CORRECTION-BILLING-V1\0"

def verify_billing(document,key,child,now):
    if not isinstance(key,bytes) or len(key)<32 or not JOB.fullmatch(child):
        raise PermissionError("Billing authority and exact child required")
    if set(document)!={"attestation","signature"}:
        raise ValueError("Invalid billing envelope")
    a=document["attestation"]
    if not isinstance(a,dict) or set(a)!={"child_job","provider_job","receipt_sha256",
            "charges","reviewed_at","final_billing_confirmed"}:
        raise ValueError("Invalid billing attestation")
    raw=json.dumps(a,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    sig=document["signature"]
    if not isinstance(sig,str) or not hmac.compare_digest(hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),sig):
        raise PermissionError("Independent billing signature required")
    if (a["child_job"]!=child or not isinstance(a["provider_job"],str)
            or not re.fullmatch(r"swayzprovider[0-9]{8}c[a-f0-9]{24}",a["provider_job"])
            or a["provider_job"][-24:]!=child[-24:]
            or not isinstance(a["receipt_sha256"],str) or not DIGEST.fullmatch(a["receipt_sha256"])
            or a["final_billing_confirmed"] is not True or type(a["reviewed_at"]) is not int
            or not 0<=int(now.timestamp())-a["reviewed_at"]<=900):
        raise PermissionError("Billing scope or freshness mismatch")
    if not isinstance(a["charges"],dict) or set(a["charges"])!={"openai","anthropic"}:
        raise ValueError("Both provider charges required")
    costs={}
    for provider,charge in a["charges"].items():
        if (not isinstance(charge,dict) or set(charge)!={"request_id","actual_gbp","source_sha256"}
                or charge["request_id"]!=a["provider_job"]+"-"+provider
                or not isinstance(charge["source_sha256"],str) or not DIGEST.fullmatch(charge["source_sha256"])
                or not isinstance(charge["actual_gbp"],str)
                or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,12})?",charge["actual_gbp"])):
            raise ValueError("Exact billing source and amount required")
        costs[provider]=Decimal(charge["actual_gbp"])
    return a,costs,hashlib.sha256(json.dumps(document,sort_keys=True,separators=(",",":")).encode("ascii")).hexdigest()

def reconcile(child):
    if os.geteuid()!=0 or not isinstance(child,str) or not JOB.fullmatch(child):
        raise PermissionError("Root operator and exact child required")
    key=private_file(KEY,4096)
    for other in (Path("/etc/swayz-collaboration/failure-adjudication.key"),
                  Path("/etc/swayz-collaboration/provider-grant-signing.key")):
        if hmac.compare_digest(key,private_file(other,4096)):
            raise PermissionError("Dedicated billing key required")
    a,costs,digest=verify_billing(read_document(EVIDENCE/(child+".json"),8192),
                                 key,child,datetime.now(timezone.utc))
    path=ROOT/"budget.sqlite3"
    private_file(path,64*1024*1024)
    budget=GBPBudget(str(path))
    try:
        row=budget.db.execute("SELECT provider_job FROM correction_budget_claims WHERE child_job=?",(child,)).fetchone()
        if row!=(a["provider_job"],):
            raise PermissionError("Provider billing identity mismatch")
        return budget.reconcile_correction_pair(child_job=child,receipt_sha256=a["receipt_sha256"],
                                               costs=costs,evidence_sha256=digest)
    finally:
        budget.close()

if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("child")
    args=parser.parse_args()
    print(json.dumps(reconcile(args.child),sort_keys=True))
