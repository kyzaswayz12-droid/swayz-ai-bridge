"""Publish and read fixed, non-sensitive provider outcomes for Slack."""
import os
from pathlib import Path
import stat

from .slack_provider_dispatch import SLACK_JOB, _publish_once


STATUS_DIR = Path("/var/lib/swayz-slack-provider-status")
FAILURES = frozenset({"provider_dispatch_failed", "review_rejected", "snapshot_preparation_failed", "offline_dispatch_failed"})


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
