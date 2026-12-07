"""Pure status verification and notification; never posts or installs."""
from .release_authority import verify_signed,SHA,DIGEST
from .release_decisions import HOSTS

STATUS_DOMAIN=b"SWAYZ-ARM-HOST-STATUS-V1\0"
STATES={"prepared_not_activated","switch_pending","validation_pending","rollback_pending",
        "rolled_back","committed"}

def status_message(envelope,*,status_key,host,target,release_sha256,commit,previous_commit,now):
    d=verify_signed(envelope,status_key,STATUS_DOMAIN)
    if (set(d)!={"version","host","target","release_sha256","commit","previous_commit",
                "state","running_commit","timestamp","runtime_verified"}
            or type(d["version"]) is not int or d["version"]!=1
            or HOSTS.get(host)!=target or (d["host"],d["target"])!=(host,target)
            or d["release_sha256"]!=release_sha256 or not DIGEST.fullmatch(release_sha256)
            or d["commit"]!=commit or d["previous_commit"]!=previous_commit
            or not SHA.fullmatch(commit) or not SHA.fullmatch(previous_commit) or commit==previous_commit
            or d["state"] not in STATES or type(now) is not int or type(d["timestamp"]) is not int
            or not 0<=now-d["timestamp"]<=120 or type(d["runtime_verified"]) is not bool):
        raise PermissionError("Invalid host status evidence")
    state=d["state"]
    if state in ("committed","rolled_back"):
        expected=commit if state=="committed" else previous_commit
        if d["runtime_verified"] is not True or d["running_commit"]!=expected:
            raise PermissionError("Terminal service state not independently verified")
        message="Installation verified." if state=="committed" else "Rollback verified; previous service restored."
    else:
        if d["runtime_verified"] is not False or d["running_commit"] is not None:
            raise PermissionError("Nonterminal state cannot certify running release")
        message={"prepared_not_activated":"Release prepared; not activated.",
                 "switch_pending":"Release switch pending; not confirmed.",
                 "validation_pending":"Runtime validation pending.",
                 "rollback_pending":"Rollback pending; restoration not confirmed."}[state]
    return f"Swayz ARM {host} / {target}: {message} Release {commit}."
