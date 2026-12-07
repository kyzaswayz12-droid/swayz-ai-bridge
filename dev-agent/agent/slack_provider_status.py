"""Publish provider outcomes and approved review patches for Slack."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat

from .slack_provider_dispatch import SLACK_JOB, _publish_once


STATUS_DIR = Path("/var/lib/swayz-slack-provider-status")
# Leave space for the status and pinned base in the bridge's completion reply.
MAX_PATCH_BYTES = 3000
FAILURE_STAGES = {
    "provider_dispatch_failed": ("dispatch", "grant", "provider_worker", "openai", "claude"),
    "review_rejected": ("claude",),
    "snapshot_preparation_failed": ("snapshot",),
    "offline_dispatch_failed": ("offline_execution",),
}
FAILURES = frozenset(FAILURE_STAGES)
ERROR_CODE = re.compile(r"http_[1-5][0-9]{2}|timeout|permission_denied|invalid_data|invalid_json|network_error|"
                        r"stop_proof_rejected|incomplete_response|process_failed|internal_error|review_rejected")


def valid_detail(state, detail):
    return (isinstance(detail, dict) and set(detail) == {"stage", "code"}
            and detail["stage"] in FAILURE_STAGES.get(state, ())
            and isinstance(detail["code"], str) and ERROR_CODE.fullmatch(detail["code"]) is not None)


def _status_path(job_id):
    if not SLACK_JOB.fullmatch(job_id):
        raise ValueError("Invalid Slack job ID")
    directory = STATUS_DIR
    if directory.resolve() != directory:
        raise PermissionError("Unexpected provider status directory")
    for parent in (directory, *directory.parents):
        info = parent.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Provider status directory must be root-controlled")
    return directory / (job_id + ".json")


def publish_failure(job_id, state, detail=None):
    if state not in FAILURES:
        raise ValueError("Unknown provider status")
    path = _status_path(job_id)
    try:
        if detail is not None:
            if not valid_detail(state, detail):
                raise ValueError("Invalid public failure detail")
            _publish_once(path.parent, path.with_suffix(".detail.json").name, detail, mode=0o644)
    finally:
        # Keep the state readable by older control services, even if writing the
        # optional detail fails. New pollers see the state after the detail.
        _publish_once(path.parent, path.name, state, mode=0o644)


def _read_status_file(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > limit:
            raise PermissionError("Invalid provider status file")
        payload = stream.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("Provider status file exceeds its size limit")
        return payload


def read_failure(job_id):
    if not SLACK_JOB.fullmatch(job_id):
        return None
    try:
        path = _status_path(job_id)
    except FileNotFoundError:
        return None
    payload = _read_status_file(path, 64)
    if payload is None:
        return None
    for failure in FAILURES:
        if payload == ('"' + failure + '"').encode("ascii"):
            return failure
    raise ValueError("Invalid provider status value")


def read_failure_detail(job_id, state):
    try:
        payload = _read_status_file(_status_path(job_id).with_suffix(".detail.json"), 128)
        if payload is None:
            return None
        detail = json.loads(payload)
    except (ValueError, OSError):
        # A missing or unreadable optional detail must not hide a terminal state.
        return None
    return detail if valid_detail(state, detail) else None


def publish_review_patch(job_id, base_sha, patch):
    if not re.fullmatch(r"[a-f0-9]{40}", base_sha) or not 0 < len(patch.encode("utf-8")) <= MAX_PATCH_BYTES:
        raise ValueError("Invalid Slack review patch")
    path = _status_path(job_id).with_suffix(".patch.json")
    digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
    _publish_once(
        path.parent, path.name, {"base_sha": base_sha, "patch": patch, "patch_sha256": digest},
        mode=0o640, group=pwd.getpwnam("swayzcontrol").pw_gid,
    )


def read_review_patch(job_id):
    limit = MAX_PATCH_BYTES * 6 + 256
    try:
        path = _status_path(job_id).with_suffix(".patch.json")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o037:
            raise PermissionError("Invalid review patch file")
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Review patch file exceeds its size limit")
    result = json.loads(payload)
    patch = result.get("patch")
    base = result.get("base_sha")
    if (not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}", base)
            or not isinstance(patch, str) or not 0 < len(patch.encode("utf-8")) <= MAX_PATCH_BYTES
            or hashlib.sha256(patch.encode("utf-8")).hexdigest() != result.get("patch_sha256")):
        raise ValueError("Invalid stored review patch")
    return {"base_sha": base, "patch": patch}


def publish_authenticated_terminal(job_id, terminal):
    """Root-published public summary; no raw logs or signing keys."""
    if (terminal.get("job_id") != job_id
            or terminal.get("host_signature_verified") is not True
            or terminal.get("state") not in ("passed", "failed", "blocked")
            or type(terminal.get("cleanup_verified")) is not bool):
        raise PermissionError("Authenticated terminal evidence required")
    path = _status_path(job_id).with_suffix(".terminal.json")
    _publish_once(path.parent, path.name, {
        "job_id": job_id, "state": terminal["state"],
        "cleanup_verified": terminal["cleanup_verified"],
    }, mode=0o644)


def read_authenticated_terminal(job_id):
    try:
        raw = _read_status_file(_status_path(job_id).with_suffix(".terminal.json"), 256)
        if raw is None:
            return None
        value = json.loads(raw)
        if (not isinstance(value, dict)
                or set(value) != {"job_id", "state", "cleanup_verified"}
                or value["job_id"] != job_id
                or value["state"] not in ("passed", "failed", "blocked")
                or type(value["cleanup_verified"]) is not bool):
            return None
        return value
    except (OSError, ValueError, PermissionError):
        return None


def publish_correction_outcome(job_id, *, state, cleanup_verified=False, tested=None):
    """Publish final correction status only after privileged outcome verification."""
    if os.geteuid()!=0 or state not in ("passed","failed","blocked",*FAILURES):
        raise PermissionError("Root correction outcome required")
    if type(cleanup_verified) is not bool:
        raise ValueError("Explicit cleanup state required")
    if state in ("passed","failed"):
        expected="authenticated_test_pass_candidate" if state=="passed" else "authenticated_test_failure"
        if (not isinstance(tested,dict) or tested.get("child_job")!=job_id
                or tested.get("state")!=expected or cleanup_verified is not True
                or tested.get("semantic_fix_verified") is not False
                or not re.fullmatch(r"[a-f0-9]{64}",tested.get("terminal_sha256",""))):
            raise PermissionError("Verified tested snapshot required")
        terminal=read_authenticated_terminal(job_id)
        if terminal is None or terminal["state"]!=state or terminal["cleanup_verified"] is not True:
            raise PermissionError("Authenticated terminal summary required")
    elif cleanup_verified:
        raise PermissionError("Unverified correction cannot certify cleanup")
    path=_status_path(job_id).with_suffix(".correction.json")
    _publish_once(path.parent,path.name,{"state":state,"correction":True,
        "cleanup_verified":cleanup_verified,"verified_fix":False},mode=0o644)


def read_correction_outcome(job_id):
    try:
        raw=_read_status_file(_status_path(job_id).with_suffix(".correction.json"),256)
        if raw is None:
            return None
        value=json.loads(raw)
        if (not isinstance(value,dict) or set(value)!={"state","correction","cleanup_verified","verified_fix"}
                or value["state"] not in ("passed","failed","blocked",*FAILURES)
                or value["correction"] is not True or value["verified_fix"] is not False
                or type(value["cleanup_verified"]) is not bool
                or (value["state"] in ("passed","failed"))!=value["cleanup_verified"]):
            return None
        return value
    except (OSError,ValueError,PermissionError):
        return None
