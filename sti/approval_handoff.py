"""Offline review handoff; no private keys, signing service or training authority."""
from . import acquire_kraken as a
from .history_approval import review,DOMAIN,verify_approval
from .knowledge import canonical,digest

def prepare(bank,record,archive,*,now,expires_at):
    if type(now) is not int or type(expires_at) is not int or not 0<expires_at-now<=30*86400:
        raise ValueError("Invalid approval lifetime")
    doc=bank.get(record)
    if now<doc["created_at"]:
        raise ValueError("Review predates evidence")
    expected=review(bank,record)
    # Independently reproduce the extraction from the publisher archive, not
    # merely trust metadata or the research writer's recorded checksum.
    if a.archive_digest(archive)!=a.PUBLISHED_SHA:
        raise PermissionError("Independent archive checksum mismatch")
    member,raw,stats=a.eligible_members(archive)[expected["pair"]]
    if (digest(raw)!=expected["raw_sha256"] or digest(canonical(stats))!=expected["coverage_sha256"]
            or member!=doc["metadata"]["member"] or a.archive_digest(archive)!=a.PUBLISHED_SHA):
        raise PermissionError("Independent extraction mismatch")
    # Recompute the recorded part receipts using their exact byte lengths.
    with archive.open("rb") as stream:
        import hashlib
        for part in doc["metadata"]["parts"]:
            remaining=part["bytes"]
            h=hashlib.sha256()
            while remaining:
                chunk=stream.read(min(1024*1024,remaining))
                if not chunk:
                    raise PermissionError("Truncated archive part")
                h.update(chunk)
                remaining-=len(chunk)
            if h.hexdigest()!=part["sha256"]:
                raise PermissionError("Archive part receipt mismatch")
        if stream.read(1):
            raise PermissionError("Unaccounted archive bytes")
    document={"version":1,"review":expected,"issued_at":now,"expires_at":expires_at,
              "decision":"approve_research_dataset_preparation"}
    return {"document":document,"document_sha256":digest(canonical(document)),
            "reviewer_signing_bytes_hex":(DOMAIN+b"reviewer\0"+canonical(document)).hex(),
            "owner_signing_bytes_hex":(DOMAIN+b"owner\0"+canonical(document)).hex(),
            "coverage":stats,"training_approved":False,"execution_authorised":False}

def accept(bank,document,*,reviewer_key,owner_key,reviewer_signature,owner_signature,now):
    result=verify_approval(bank,document,reviewer_key=reviewer_key,owner_key=owner_key,
        reviewer_signature=reviewer_signature,owner_signature=owner_signature,now=now)
    # Preserve the original signatures; a receipt alone is never authority.
    receipt={"document":document,"reviewer_key":reviewer_key.hex(),"owner_key":owner_key.hex(),
             "reviewer_signature":reviewer_signature.hex(),"owner_signature":owner_signature.hex(),
             "verified_at":now,"result":result}
    sha=bank.put(canonical(receipt))
    return {"receipt_sha256":sha,**result}
