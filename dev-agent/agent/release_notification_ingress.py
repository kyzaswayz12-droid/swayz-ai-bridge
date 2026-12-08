"""Fixed protected inbox for notification account. Never signs or installs."""
import json
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .release_stage_service import read_fixed
from .release_authority import digest
from .release_decisions import HOSTS
CONFIG=Path("/etc/swayz-arm")

def import_review(outbox,*,now):
    path=CONFIG/"notification-inbox/review.json"
    if not path.exists():
        return None
    item=json.loads(read_fixed(path,65536))
    if set(item)!={"request","release"}:
        raise PermissionError("Invalid review inbox")
    key=Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"release-public.key",32))
    return outbox.queue_review(item["request"],item["release"],release_key=key,now=now)

def import_status(outbox,*,now):
    path=CONFIG/"notification-inbox/status.json"
    if not path.exists():
        return None
    item=json.loads(read_fixed(path,65536))
    if set(item)!={"review","release","status"}:
        raise PermissionError("Invalid status inbox")
    from .release_authority import verify_signed,RELEASE_DOMAIN
    from .release_notifications import review_message
    key=Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/"release-public.key",32))
    r=verify_signed(item["release"],key,RELEASE_DOMAIN)
    review=item["review"]
    review_message(review)
    if digest(r)!=review["release_sha256"] or any(r[k]!=review[k] for k in
            ("commit","previous_commit","target","artifact_sha256","ci_run_id","expires_at")):
        raise PermissionError("Status review mismatch")
    host=review["host"]
    if HOSTS.get(host)!=review["target"]:
        raise PermissionError("Invalid status host")
    status_key=Ed25519PublicKey.from_public_bytes(read_fixed(CONFIG/(host+"-status-public.key"),32))
    return outbox.queue_status(item["status"],status_key=status_key,host=host,
        target=review["target"],release_sha256=review["release_sha256"],
        commit=review["commit"],previous_commit=review["previous_commit"],now=now)
