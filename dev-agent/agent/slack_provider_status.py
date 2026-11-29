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
FAILURES = frozenset({"provider_dispatch_failed", "review_rejected", "snapshot_preparation_failed", "offline_dispatch_failed"})
# Leave space for the status and pinned base in the bridge's completion reply.
MAX_PATCH_BYTES = 3000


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


def publish_failure(job_id, state):
    if state not in FAILURES:
        raise ValueError("Unknown provider status")
    path = _status_path(job_id)
    _publish_once(path.parent, path.name, state, mode=0o644)


def read_failure(job_id):
    if not SLACK_JOB.fullmatch(job_id):
        return None
    try:
        path = _status_path(job_id)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 64:
            raise PermissionError("Invalid provider status file")
        payload = stream.read(65)
    for failure in FAILURES:
        if payload == ('"' + failure + '"').encode("ascii"):
            return failure
    raise ValueError("Invalid provider status value")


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
