"""Durable, scoped approval intake. Receipts grant no direct executor access."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3


_SLACK_TS = re.compile(r"[0-9]{1,15}\.[0-9]{1,9}")
_CHANNEL = re.compile(r"[CG][A-Z0-9]{2,31}")
_USER = re.compile(r"[UW][A-Z0-9]{2,31}")
_FIELDS = {"channel", "user", "event_ts", "thread_ts", "scope", "max_usd_cents"}


def validate_slack_approval(job_id, approval, issued_at, *, development=False):
    fields = _FIELDS | {"task"} if development else _FIELDS
    if (not isinstance(approval, dict) or set(approval) != fields
            or any(not isinstance(approval[key], str) for key in fields - {"max_usd_cents"})
            or type(issued_at) is not int):
        raise ValueError("Invalid Slack approval schema")
    channel, user = approval["channel"], approval["user"]
    event_ts, thread_ts = approval["event_ts"], approval["thread_ts"]
    if (not _CHANNEL.fullmatch(channel) or not _USER.fullmatch(user)
            or not _SLACK_TS.fullmatch(event_ts) or not _SLACK_TS.fullmatch(thread_ts)):
        raise ValueError("Invalid Slack approval identity")
    if abs(issued_at - int(event_ts.split(".", 1)[0])) > 60:
        raise PermissionError("Slack approval event expired")
    scope = "offline-development-v1" if development else "label-validator-v1"
    if development and (not 1 <= len(approval["task"]) <= 400
                        or approval["task"].strip() != approval["task"]):
        raise ValueError("Invalid development description")
    if (approval["scope"] != scope or type(approval["max_usd_cents"]) is not int
            or approval["max_usd_cents"] != 5):
        raise PermissionError("Slack approval outside the supported scope or cap")
    expected = "slack-" + hashlib.sha256(f"{channel}:{event_ts}".encode()).hexdigest()[:24]
    if job_id != expected:
        raise PermissionError("Slack approval job ID mismatch")


class SlackApprovalStore:
    def __init__(self, path, owner, channel, *, development=False):
        self.path = Path(path)
        if (not self.path.is_absolute() or self.path.resolve() != self.path
                or not self.path.is_file()):
            raise PermissionError("Pre-provisioned approval database required")
        if (not isinstance(owner, str) or not _USER.fullmatch(owner)
                or not isinstance(channel, str) or not _CHANNEL.fullmatch(channel)):
            raise PermissionError("Pinned Slack approval owner and channel required")
        self.table = "slack_development_approvals" if development else "slack_run_approvals"
        self.owner = owner
        self.channel = channel
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
                job_id TEXT PRIMARY KEY, signed_request BLOB NOT NULL, signature TEXT NOT NULL
            )""")

    def register(self, request, raw, signature):
        approval = request["approval"]
        if (approval["user"], approval["channel"]) != (self.owner, self.channel):
            raise PermissionError("Slack approval must come from the pinned owner and channel")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"INSERT OR IGNORE INTO {self.table} VALUES (?, ?, ?)",
                       (request["job_id"], raw, signature))
            row = db.execute(f"SELECT signed_request FROM {self.table} WHERE job_id=?",
                             (request["job_id"],)).fetchone()
            # Nonce and delivery time can differ for a repeated Slack event.
            if json.loads(row[0])["approval"] != approval:
                raise PermissionError("Conflicting approval already exists for this job")

    def contains(self, job_id):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(f"SELECT 1 FROM {self.table} WHERE job_id=?", (job_id,)).fetchone() is not None
