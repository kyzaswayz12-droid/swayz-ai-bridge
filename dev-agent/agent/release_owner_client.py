"""Owner-side portable package verification.

Run only in an independent owner-controlled environment. No key generation,
network, server signing, installation or automatic confirmation.
"""
from datetime import datetime,timezone
import re
from .release_authority import canonical,digest,verify_signed,verify_admission,RELEASE_DOMAIN,APPROVAL_DOMAIN,REPOSITORY,SHA,DIGEST
from .release_decisions import HOSTS

def review_package(package,*,release_key,expected_request,expected_host,expected_target,expected_current_commit,now):
    if (not isinstance(package,dict) or set(package)!={"request_sha256","release","document","signing_bytes_hex","execution_authorised"}
            or package["execution_authorised"] is not False
            or not isinstance(expected_request,str) or not DIGEST.fullmatch(expected_request)
            or package["request_sha256"]!=expected_request or type(now) is not int
            or HOSTS.get(expected_host)!=expected_target):
        raise PermissionError("Unexpected owner signing package")
    r=verify_signed(package["release"],release_key,RELEASE_DOMAIN)
    d=package["document"]
    if (set(r)!={"version","repository","commit","previous_commit","target","artifact_sha256",
                "artifact_bytes","ci_run_id","issued_at","expires_at"}
            or type(r["version"]) is not int or r["version"]!=1 or r["repository"]!=REPOSITORY
            or r["target"]!=expected_target or r["previous_commit"]!=expected_current_commit
            or r["commit"]==r["previous_commit"]
            or any(not isinstance(r[k],str) or not SHA.fullmatch(r[k]) for k in ("commit","previous_commit"))
            or not isinstance(r["artifact_sha256"],str) or not DIGEST.fullmatch(r["artifact_sha256"])
            or type(r["artifact_bytes"]) is not int or not 1<=r["artifact_bytes"]<=64*1024*1024
            or type(r["ci_run_id"]) is not int or r["ci_run_id"]<=0
            or any(type(r[k]) is not int for k in ("issued_at","expires_at"))
            or not r["issued_at"]<=now<r["expires_at"]
            or not 0<r["expires_at"]-r["issued_at"]<=86400):
        raise PermissionError("Release outside owner policy")
    review={"host":expected_host,"target":expected_target,"commit":r["commit"],
        "previous_commit":r["previous_commit"],"release_sha256":digest(r),
        "artifact_sha256":r["artifact_sha256"],"ci_run_id":r["ci_run_id"],
        "expires_at":r["expires_at"],"execution_authorised":False}
    if digest(review)!=expected_request:
        raise PermissionError("Displayed review fingerprint mismatch")
    if (not isinstance(d,dict) or set(d)!={"version","release_sha256","host","target","nonce","issued_at","expires_at","action"}
            or type(d["version"]) is not int or d["version"]!=1
            or d["release_sha256"]!=digest(r) or d["host"]!=expected_host
            or d["target"]!=expected_target or d["action"]!="install_once"
            or not isinstance(d["nonce"],str) or not re.fullmatch(r"[a-f0-9]{32,64}",d["nonce"])
            or any(type(d[k]) is not int for k in ("issued_at","expires_at"))
            or not r["issued_at"]<=d["issued_at"]<=now<d["expires_at"]<=r["expires_at"]
            or not 0<d["expires_at"]-d["issued_at"]<=900):
        raise PermissionError("Invalid approval scope")
    raw=APPROVAL_DOMAIN+canonical(d)
    if package["signing_bytes_hex"]!=raw.hex():
        raise PermissionError("Signing bytes mismatch")
    return {**review,"request_sha256":expected_request,"approval_expires_at":d["expires_at"],
            "artifact_bytes":r["artifact_bytes"],"signing_bytes_hex":raw.hex(),
            "state":"owner_confirmation_required"}

def confirm_and_sign(package,*,confirmed_request,signer,owner_key,**policy):
    """Signer must be an independently provisioned owner-side callable.

    The caller must obtain explicit confirmation of the full displayed review.
    No server or Slack integration may supply this callable automatically.
    """
    display=review_package(package,**policy)
    if confirmed_request!=display["request_sha256"] or not callable(signer):
        raise PermissionError("Exact owner confirmation required")
    raw=bytes.fromhex(display["signing_bytes_hex"])
    signature=signer(raw)
    if not isinstance(signature,bytes) or len(signature)!=64:
        raise PermissionError("Invalid owner signature")
    verify_admission(package["release"],{"document":package["document"],"signature":signature.hex()},
        release_key=policy["release_key"],owner_key=owner_key,
        now=datetime.fromtimestamp(policy["now"],timezone.utc),
        expected_host=policy["expected_host"],target=policy["expected_target"],
        current_commit=policy["expected_current_commit"])
    return {"request_sha256":display["request_sha256"],"signature":signature.hex(),
            "execution_authorised":False}
