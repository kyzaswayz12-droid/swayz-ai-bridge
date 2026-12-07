"""Pure notification formatting; no Slack posting or external calls."""
from datetime import datetime,timezone
from .release_authority import SHA,DIGEST,digest
from .release_decisions import HOSTS

def review_message(request):
    fields={"host","target","commit","previous_commit","release_sha256","artifact_sha256",
            "ci_run_id","expires_at","execution_authorised"}
    if set(request)!=fields|{"request_sha256","state"}:
        raise ValueError("Unexpected review fields")
    if (request["state"]!="awaiting_owner_decision" or request["execution_authorised"] is not False
            or HOSTS.get(request["host"])!=request["target"]
            or any(not isinstance(request[k],str) or not SHA.fullmatch(request[k]) for k in ("commit","previous_commit"))
            or any(not isinstance(request[k],str) or not DIGEST.fullmatch(request[k])
                   for k in ("release_sha256","artifact_sha256","request_sha256"))
            or type(request["ci_run_id"]) is not int or request["ci_run_id"]<=0
            or type(request["expires_at"]) is not int
            or digest({k:request[k] for k in fields})!=request["request_sha256"]):
        raise PermissionError("Invalid review identity")
    expiry=datetime.fromtimestamp(request["expires_at"],timezone.utc).isoformat()
    ref=request["request_sha256"]
    return "\n".join(("Swayz ARM release review — NOT installed",
        "Target: "+request["host"]+" / "+request["target"],
        "Current: "+request["previous_commit"],"Candidate: "+request["commit"],
        "Archive SHA-256: "+request["artifact_sha256"],
        "CI run: "+str(request["ci_run_id"]),"Expires: "+expiry,
        "Approve: swayz release approve "+ref,"Reject: swayz release reject "+ref,
        "Approval records intent only. Independent installation signature required."))

def decision_message(result):
    if (set(result)!={"request_sha256","state","execution_authorised"}
            or result["execution_authorised"] is not False
            or not isinstance(result["request_sha256"],str)
            or not DIGEST.fullmatch(result["request_sha256"])):
        raise PermissionError("Unverified decision response")
    state=result["state"]
    if state=="approved_pending_independent_signature":
        return "Release approval recorded; independent installation signature still required. Nothing installed."
    if state=="rejected":
        return "Release rejected. Nothing installed."
    raise PermissionError("Unexpected decision state")
