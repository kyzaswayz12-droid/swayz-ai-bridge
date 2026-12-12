"""Verify two independently provisioned Ed25519 approvals.

No key generation, automatic signing, provider calls, training or deployment.
Trust keys must be pinned outside the research writer's control. The caller
must enforce that operational boundary; this module cannot prove reviewer identity.
"""
import json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from .knowledge import canonical,digest,SHA
from .history import inspect_csv,coverage,END
from .acquire_kraken import PUBLISHED_SHA,BASE,PARTS,MEMBERS,SOURCE_PAGE

DOMAIN=b"SWAYZ-STI-HISTORY-APPROVAL-V1\0"
PURPOSE="historical_ohlcvt_research_only"

def review(bank,record):
    doc=bank.get(record)
    m=doc["metadata"]
    if (doc["kind"]!="market_evidence" or doc["execution_authorised"] is not False
            or m.get("source")!="kraken_ohlcvt" or m.get("source_page")!=SOURCE_PAGE
            or m.get("publisher_archive_sha256")!=PUBLISHED_SHA
            or m.get("publisher_checksum_matched") is not True
            or m.get("training_approved") is not False or m.get("frozen_experiment") is not False
            or m.get("development_only") is not True or m.get("interval_seconds")!=3600
            or MEMBERS.get(m.get("member"))!=m.get("pair")
            or len(doc["artifacts"])!=2 or m.get("raw_sha256") not in doc["artifacts"]):
        raise PermissionError("Not eligible publisher evidence")
    raw=bank.read(m["raw_sha256"])
    proof=next(a for a in doc["artifacts"] if a!=m["raw_sha256"])
    if json.loads(bank.read(proof))!=m:
        raise PermissionError("Provenance mismatch")
    parts=m.get("parts")
    if not isinstance(parts,list) or len(parts)!=len(PARTS):
        raise PermissionError("Missing download receipts")
    for part,name in zip(parts,PARTS):
        if (not isinstance(part,dict) or set(part)!={"url","bytes","sha256"}
                or part["url"]!=BASE+name or type(part["bytes"]) is not int or part["bytes"]<=0
                or not isinstance(part["sha256"],str) or not SHA.fullmatch(part["sha256"])):
            raise PermissionError("Invalid download receipt")
    stats=coverage(inspect_csv(raw))
    if stats!=m["coverage"] or not stats["classified_hours"] or stats["last_close"]>END:
        raise PermissionError("Coverage mismatch or no usable lookback")
    return {"record":record,"raw_sha256":m["raw_sha256"],"archive_sha256":PUBLISHED_SHA,
            "provenance_sha256":proof,"coverage_sha256":digest(canonical(stats)),
            "pair":m["pair"],"first_open":stats["first_open"],"last_close":stats["last_close"],
            "purpose":PURPOSE,"historical_availability_assumed":True,
            "executable_liquidity_verified":False,"execution_authorised":False}

def verify_approval(bank,document,*,reviewer_key,owner_key,reviewer_signature,owner_signature,now):
    if (not isinstance(document,dict) or set(document)!={"version","review","issued_at","expires_at","decision"}
            or type(document["version"]) is not int or document["version"]!=1
            or document["decision"]!="approve_research_dataset_preparation"
            or type(now) is not int or any(type(document[k]) is not int for k in ("issued_at","expires_at"))
            or not document["issued_at"]<=now<document["expires_at"]
            or not 0<document["expires_at"]-document["issued_at"]<=30*86400
            or not isinstance(reviewer_key,bytes) or len(reviewer_key)!=32
            or not isinstance(owner_key,bytes) or len(owner_key)!=32 or reviewer_key==owner_key
            or not isinstance(reviewer_signature,bytes) or len(reviewer_signature)!=64
            or not isinstance(owner_signature,bytes) or len(owner_signature)!=64):
        raise PermissionError("Invalid independent approval")
    expected=review(bank,document["review"]["record"])
    if document["review"]!=expected:
        raise PermissionError("Evidence substitution")
    if document["issued_at"]<bank.get(expected["record"])["created_at"]:
        raise PermissionError("Approval predates evidence")
    try:
        for role,key,sig in ((b"reviewer",reviewer_key,reviewer_signature),(b"owner",owner_key,owner_signature)):
            Ed25519PublicKey.from_public_bytes(key).verify(sig,DOMAIN+role+b"\0"+canonical(document))
    except (InvalidSignature,ValueError) as exc:
        raise PermissionError("Independent signature verification failed") from exc
    return {"approval_sha256":digest(canonical(document)),"review":expected,
            "expires_at":document["expires_at"],"dataset_preparation_approved":True,
            "training_approved":False,"execution_authorised":False}
