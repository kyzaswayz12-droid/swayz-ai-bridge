"""Fail-closed, replay-resistant authenticated control messages.

Transport TLS and key distribution are external requirements. This module
does not start a network listener, Docker, or an autonomous agent.
"""
import hashlib
import hmac
import json
import re
import sqlite3
import time

from .slack_approval import validate_slack_approval

_ACTIONS = {"status", "suggest", "stop", "job_status", "develop", "stage", "approve_label_validator", "approve_development", "approve_correction"}
_JOB = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NONCE = re.compile(r"^[a-f0-9]{32,64}$")


def verify_control_request(raw, signature, key):
    """Verify stored signed bytes without consuming or refreshing the nonce."""
    if not isinstance(raw, bytes) or len(raw) > 1024 or not isinstance(signature, str):
        raise ValueError("Invalid request")
    if not re.fullmatch(r"[a-f0-9]{64}", signature):
        raise ValueError("Invalid signature format")
    expected = hmac.new(key, b"SWAYZ-CONTROL-V1\0" + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise PermissionError("Invalid request signature")
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("Invalid request JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("action"), str):
        raise ValueError("Invalid control schema")
    fields = {"action", "job_id", "nonce", "timestamp"}
    if data["action"] in ("develop", "stage"):
        fields.add("task")
    if data["action"] in ("approve_label_validator", "approve_development", "approve_correction"):
        fields.add("approval")
    if set(data) != fields:
        raise ValueError("Invalid control schema")
    if data["action"] not in _ACTIONS:
        raise PermissionError("Unsupported control action")
    if data["action"] in ("develop", "stage"):
        if not isinstance(data["job_id"], str) or not _JOB.fullmatch(data["job_id"]):
            raise ValueError("Invalid job ID")
        if not isinstance(data["task"], str) or not 1 <= len(data["task"].strip()) <= 400:
            raise ValueError("Invalid development task")
    elif data["action"] in ("approve_label_validator", "approve_development"):
        validate_slack_approval(data["job_id"], data["approval"], data["timestamp"],
                                development=data["action"] == "approve_development")
    elif data["action"] == "approve_correction":
        a = data["approval"]
        if (not isinstance(data["job_id"],str) or not re.fullmatch(r"slack-[a-f0-9]{24}",data["job_id"])
                or not isinstance(a,dict) or set(a)!={"user","channel","event_ts","request_sha256","scope","max_usd_cents"}
                or any(not isinstance(a[k],str) for k in set(a)-{"max_usd_cents"})
                or not re.fullmatch(r"[UW][A-Z0-9]{2,31}",a["user"])
                or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",a["channel"])
                or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",a["event_ts"])
                or not re.fullmatch(r"[a-f0-9]{64}",a["request_sha256"])
                or a["scope"]!="development-correction-v1" or type(a["max_usd_cents"]) is not int
                or a["max_usd_cents"]!=5):
            raise ValueError("Invalid correction approval")
    elif data["action"] == "job_status":
        if not isinstance(data["job_id"], str) or not _JOB.fullmatch(data["job_id"]):
            raise ValueError("Invalid job ID")
    elif data["job_id"] is not None:
        raise ValueError("Unexpected job ID")
    if not isinstance(data["nonce"], str) or not _NONCE.fullmatch(data["nonce"]):
        raise ValueError("Invalid nonce")
    if type(data["timestamp"]) is not int:
        raise ValueError("Invalid control timestamp")
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if canonical != raw:
        raise ValueError("Noncanonical request")
    return data


class ControlAuthenticator:
    def __init__(self, database_path, key):
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("Control key must contain at least 32 bytes")
        if database_path == ":memory:" or not isinstance(database_path, str) or not database_path:
            raise ValueError("Persistent replay database required")
        self._key = key
        self.db = sqlite3.connect(database_path, timeout=10, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("CREATE TABLE IF NOT EXISTS control_nonces (nonce TEXT PRIMARY KEY, seen_at INTEGER NOT NULL)")

    def verify(self, raw, signature, *, now=None):
        data = verify_control_request(raw, signature, self._key)
        current = int(time.time()) if now is None else int(now)
        if abs(current - data["timestamp"]) > 60:
            raise PermissionError("Stale control request")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("DELETE FROM control_nonces WHERE seen_at < ?", (current - 3600,))
            inserted = self.db.execute("INSERT OR IGNORE INTO control_nonces(nonce,seen_at) VALUES(?,?)",
                                       (data["nonce"], current))
            if inserted.rowcount != 1:
                raise PermissionError("Replayed control request")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return data

    def close(self):
        self.db.close()
