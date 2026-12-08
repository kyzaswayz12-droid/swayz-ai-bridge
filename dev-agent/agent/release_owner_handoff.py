"""Independent signature handoff, never signs or installs.

Slack receipt alone is insufficient. Owner signs the returned canonical
document using an independently controlled Ed25519 key.
"""
import hashlib
import hmac
import json
import secrets
from datetime import datetime,timezone
from .release_authority import canonical,digest,verify_signed,verify_admission,RELEASE_DOMAIN,APPROVAL_DOMAIN,DIGEST
from .release_decisions import DOMAIN

def signing_request(store,request_sha256,*,receipt_key,owner,channel,release_key,now):
    if (not isinstance(request_sha256,str) or not DIGEST.fullmatch(request_sha256)
            or not isinstance(receipt_key,bytes) or len(receipt_key)<32 or type(now) is not int):
        raise PermissionError("Invalid signing request")
    row=store.db.execute("""SELECT r.document,r.release_envelope,d.receipt,d.signature
        FROM arm_requests r JOIN arm_decisions d USING(request_sha256)
        WHERE r.request_sha256=?""",(request_sha256,)).fetchone()
    if row is None:
        raise PermissionError("No recorded approval")
    review,release,receipt,signature=row
    review=json.loads(review)
    release=json.loads(release)
    decision=json.loads(receipt)
    if (digest(review)!=request_sha256 or canonical(decision)!=receipt
            or not hmac.compare_digest(hmac.new(receipt_key,DOMAIN+receipt,hashlib.sha256).hexdigest(),signature)
            or decision.get("request_sha256")!=request_sha256 or decision.get("decision")!="approve"
            or decision.get("owner")!=owner or decision.get("channel")!=channel):
        raise PermissionError("Unverified owner decision")
    r=verify_signed(release,release_key,RELEASE_DOMAIN)
    if (digest(r)!=review["release_sha256"] or r["target"]!=review["target"]
            or r["commit"]!=review["commit"] or r["previous_commit"]!=review["previous_commit"]
            or r["expires_at"]!=review["expires_at"] or not r["issued_at"]<=now<r["expires_at"]):
        raise PermissionError("Review no longer valid")
    document={"version":1,"release_sha256":digest(r),"host":review["host"],"target":review["target"],
              "nonce":secrets.token_hex(32),"issued_at":now,"expires_at":min(now+900,r["expires_at"]),
              "action":"install_once"}
    return {"request_sha256":request_sha256,"release":release,"document":document,
            "signing_bytes_hex":(APPROVAL_DOMAIN+canonical(document)).hex(),
            "execution_authorised":False}

def verify_handoff(handoff,signature,*,release_key,owner_key,now,host,target,current_commit):
    if handoff.get("execution_authorised") is not False:
        raise PermissionError("Unexpected authority")
    approval={"document":handoff["document"],"signature":signature}
    admitted=verify_admission(handoff["release"],approval,release_key=release_key,
        owner_key=owner_key,now=datetime.fromtimestamp(now,timezone.utc),expected_host=host,
        target=target,current_commit=current_commit)
    return {"release":handoff["release"],"approval":approval,"admission":admitted,
            "execution_authorised":False}
