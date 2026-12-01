"""Root-issued, short-lived authority for one reviewed offline manifest."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from .slack_provider_dispatch import SLACK_JOB, _publish_once


PERMIT_ROOT = Path("/var/lib/swayz-slack-offline-permits")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_LIFETIME_SECONDS = 390


def assert_slack_armed(control_db, generation):
    if type(generation) is not int or generation < 0:
        raise PermissionError("Slack execution generation required")
    path = Path(control_db)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise PermissionError("Authoritative stop database unavailable")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            row = db.execute(
                "SELECT stopped,generation FROM agent_control JOIN stop_generation USING(id) WHERE id=1"
            ).fetchone()
    except sqlite3.Error as exc:
        raise PermissionError("Slack execution stop generation unavailable") from exc
    if row != (1, generation):
        raise PermissionError("Slack execution disarmed")


def _permit_path(job_id, manifest):
    if not isinstance(job_id, str) or not SLACK_JOB.fullmatch(job_id):
        raise PermissionError("Invalid scoped job ID")
    if not isinstance(manifest, str) or not _DIGEST.fullmatch(manifest):
        raise PermissionError("Invalid scoped manifest")
    if PERMIT_ROOT.resolve() != PERMIT_ROOT:
        raise PermissionError("Unprotected Slack permit directory")
    for directory in (PERMIT_ROOT, *PERMIT_ROOT.parents):
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Unprotected Slack permit directory")
    return PERMIT_ROOT / (job_id + ".json")


@contextmanager
def issue_offline_permit(control_db, *, job_id, manifest, generation):
    if os.geteuid() != 0:
        raise PermissionError("Root-controlled Slack dispatch required")
    target = _permit_path(job_id, manifest)
    assert_slack_armed(control_db, generation)
    _publish_once(target.parent, target.name, {
        "manifest": manifest, "generation": generation,
        "expires_at": int(time.time()) + _LIFETIME_SECONDS,
    })
    try:
        assert_slack_armed(control_db, generation)
        yield
    finally:
        target.unlink()


def require_offline_permit(control_db, job_id, manifest):
    try:
        target = _permit_path(job_id, manifest)
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size > 1024:
                raise PermissionError("Unprotected Slack execution permit")
            data = json.loads(stream.read(1025))
        if (not isinstance(data, dict) or set(data) != {"manifest", "generation", "expires_at"}
                or data["manifest"] != manifest or type(data["expires_at"]) is not int
                or data["expires_at"] < time.time()):
            raise PermissionError("Slack execution permit expired or mismatched")
        assert_slack_armed(control_db, data["generation"])
    except (OSError, ValueError) as exc:
        raise PermissionError("Slack execution permit unavailable") from exc
