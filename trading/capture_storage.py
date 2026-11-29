"""Bound the compressed bytes retained by one market capture process."""
from contextlib import contextmanager
import fcntl
import gzip
import io
import re

_ARCHIVE = re.compile(
    r"(?P<session>(?:coinbase|kraken)-[0-9]+-(?:[0-9a-f]{8}|[0-9a-f]{32}-[0-9]+))\.(?:book|trades)\.csv\.gz(?P<pending>\.part)?"
)


class ArchiveCapacityError(OSError):
    pass


class CaptureStorage:
    def __init__(self, directory, limit):
        self.directory = directory
        self.limit = limit
        self.used = 0
        self.finished = {}

    @contextmanager
    def locked(self):
        with (self.directory / ".capture.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.used = 0
            self.finished.clear()
            for path in self.directory.iterdir():
                match = _ARCHIVE.fullmatch(path.name)
                if not match or path.is_symlink() or not path.is_file():
                    continue
                if match["pending"]:
                    path.unlink()
                else:
                    self.used += path.stat().st_size
                    self.finished.setdefault(match["session"], []).append(path)
            self.reserve(0)
            yield self

    def reserve(self, added):
        while self.used + added > self.limit and self.finished:
            session = min(self.finished, key=lambda key: int(key.split("-")[1]))
            for path in self.finished.pop(session):
                self.discard(path)
        if self.used + added > self.limit:
            raise ArchiveCapacityError("Active market recordings exceed the capture storage cap")

    def discard(self, path):
        if path.exists():
            size = path.stat().st_size
            path.unlink()
            self.used -= size

    def finalize(self, session, paths):
        self.finished[session] = paths

    @contextmanager
    def open(self, path):
        with path.open("xb", buffering=0) as raw:
            storage = self

            class BoundedWriter:
                def flush(self):
                    raw.flush()

                def write(self, data):
                    storage.reserve(len(data))
                    written = raw.write(data)
                    storage.used += written
                    if written != len(data):
                        raise OSError("Incomplete market capture write")
                    return written

            with gzip.GzipFile(filename="", fileobj=BoundedWriter(), mode="wb") as compressed:
                with io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text:
                    yield text
