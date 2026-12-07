"""Protected write-once terminal evidence storage; never correction authority."""
import json
import os
import stat
import tempfile
from pathlib import Path
from .executor_terminal_evidence import JOB, verify_terminal

ROOT = Path("/var/lib/swayz-executor")


def _check_directory(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise PermissionError("Unsafe evidence directory")
    for parent in (path, *path.parents):
        info = parent.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Unprotected evidence directory")
    return path


def _path(directory, job_id):
    if not isinstance(job_id, str) or not JOB.fullmatch(job_id):
        raise ValueError("Invalid job identity")
    return _check_directory(directory) / (job_id + ".terminal.json")


def persist_terminal(directory, envelope, key, **identity):
    """Verify before publishing; existing records are never replaced."""
    verified = verify_terminal(envelope, key, **identity)
    path = _path(directory, verified["job_id"])
    raw = json.dumps(envelope, sort_keys=True, separators=(",",":"), ensure_ascii=True).encode("ascii")
    fd, temporary = tempfile.mkstemp(prefix=".terminal-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        os.unlink(temporary)
    return verified


def read_terminal(directory, key, **identity):
    """Read a bounded root-owned regular file and reverify its exact binding."""
    path = _path(directory, identity["job_id"])
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o077 or info.st_size > 8192):
            raise PermissionError("Unprotected terminal evidence")
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("Terminal evidence too large")
    return verify_terminal(json.loads(raw), key, **identity)
