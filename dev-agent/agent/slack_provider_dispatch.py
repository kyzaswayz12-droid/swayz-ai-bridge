"""Claim an authenticated Slack approval for a single provider-only handoff."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

from .control_authentication import verify_control_request


SLACK_JOB = re.compile(r"slack-[a-f0-9]{24}")
APPROVAL_TTL_SECONDS = 120


class ProviderCommandFailure(RuntimeError):
    def __init__(self, stage, code):
        super().__init__(stage, code)
        self.stage = stage
        self.code = code


def failure_detail(stage, error):
    if isinstance(error, ProviderCommandFailure):
        return {"stage": error.stage, "code": error.code}
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        code = "timeout"
    elif isinstance(error, PermissionError):
        code = "permission_denied"
    elif isinstance(error, ValueError):
        code = "invalid_data"
    elif isinstance(error, subprocess.CalledProcessError):
        code = "process_failed"
    else:
        code = "internal_error"
    return {"stage": stage, "code": code}


@dataclass(frozen=True)
class ProviderDispatch:
    slack_job: str
    provider_job: str
    receipt_sha256: str
    expires_at: int
    task: str | None = None


def find_approval(database, *, key, owner, channel, claims, now, armed_at=0, development=False, expected_job=None, expected_task=None):
    """Find a fresh authenticated approval. Invalid and spent receipts are ignored."""
    table = "slack_development_approvals" if development else "slack_run_approvals"
    action = "approve_development" if development else "approve_label_validator"
    if expected_job is not None or expected_task is not None:
        if (not development or not isinstance(expected_job, str) or not SLACK_JOB.fullmatch(expected_job)
                or not isinstance(expected_task, str) or not 1 <= len(expected_task) <= 400
                or expected_task.strip() != expected_task):
            raise PermissionError("Exact development approval required")
    with closing(sqlite3.connect(Path(database).as_uri() + "?mode=ro", uri=True)) as db:
        if expected_job is None:
            rows = db.execute(
                f"SELECT job_id, signed_request, signature FROM {table} ORDER BY rowid DESC LIMIT 100"
            ).fetchall()
        else:
            rows = db.execute(
                f"SELECT job_id, signed_request, signature FROM {table} WHERE job_id=?", (expected_job,)
            ).fetchall()
    for job_id, raw, signature in reversed(rows):
        if not isinstance(job_id, str) or not SLACK_JOB.fullmatch(job_id):
            continue
        if os.path.lexists(Path(claims) / (job_id + ".claim.json")):
            continue
        try:
            request = verify_control_request(raw, signature, key)
        except (PermissionError, ValueError):
            continue
        if request["action"] != action or request["job_id"] != job_id:
            continue
        approval = request["approval"]
        if expected_job is not None and (job_id != expected_job or approval.get("task") != expected_task):
            continue
        event_at = int(approval["event_ts"].split(".", 1)[0])
        if (approval["user"], approval["channel"]) != (owner, channel):
            continue
        if event_at < armed_at or request["timestamp"] > now or not 0 <= now - event_at <= APPROVAL_TTL_SECONDS:
            continue
        day = datetime.fromtimestamp(event_at, timezone.utc).strftime("%Y%m%d")
        # Keep the provider identifier within the existing reviewed snapshot grammar.
        provider_job = "swayzprovider" + day + "s" + job_id.removeprefix("slack-")
        return ProviderDispatch(job_id, provider_job, hashlib.sha256(raw).hexdigest(),
                                event_at + APPROVAL_TTL_SECONDS, approval.get("task"))
    return None


def _publish_once(directory, name, data, *, mode=0o600, group=None):
    path = Path(directory)
    fd, temporary = tempfile.mkstemp(prefix=".slack-provider-", dir=path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            if group is not None:
                os.fchown(stream.fileno(), -1, group)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.link(temporary, path / name)
        directory_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        os.unlink(temporary)


def dispatch_once(approval, *, claims, run_provider, prepare_reviewed, execute_reviewed=None):
    """Persist the claim before side effects and never rerun an uncertain attempt."""
    context = {
        "slack_job": approval.slack_job, "provider_job": approval.provider_job,
        "receipt_sha256": approval.receipt_sha256,
    }
    if approval.task is not None:
        context["task_sha256"] = hashlib.sha256(approval.task.encode("utf-8")).hexdigest()
    _publish_once(claims, approval.slack_job + ".claim.json", context)
    try:
        result = run_provider(approval)
        state = result.get("state")
        digest = result.get("proposal_sha256")
        if (result.get("job_id") != approval.provider_job or type(result.get("provider_calls")) is not int
                or result["provider_calls"] != 2 or state not in ("operator_review_required", "review_rejected")
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or result.get("docker_executed") is not False or type(result.get("github_writes")) is not int
                or result["github_writes"] != 0):
            raise PermissionError("Provider result does not match the claimed Slack run")
    except Exception as exc:
        _publish_once(claims, approval.slack_job + ".result.json",
                      {**context, "state": "provider_dispatch_failed", "error": type(exc).__name__,
                       "failure_detail": failure_detail("dispatch", exc)})
        raise
    outcome = {**context, "state": state, "proposal_sha256": digest}
    if state == "review_rejected":
        outcome["failure_detail"] = {"stage": "claude", "code": "review_rejected"}
    if state == "operator_review_required":
        try:
            prepared = prepare_reviewed(approval, digest)
            if (prepared.get("job_id"), prepared.get("proposal_sha256"), prepared.get("state")) != (
                    approval.slack_job, digest, "awaiting_operator_approval"):
                raise PermissionError("Prepared snapshot does not match the claimed Slack run")
            outcome.update(state="snapshot_ready", metadata=prepared["metadata"])
        except Exception as exc:
            _publish_once(claims, approval.slack_job + ".result.json",
                          {**outcome, "state": "snapshot_preparation_failed", "error": type(exc).__name__,
                           "failure_detail": failure_detail("snapshot", exc)})
            raise
    if outcome["state"] == "snapshot_ready" and execute_reviewed is not None:
        try:
            execution = execute_reviewed(approval, prepared)
            if execution == {"state": "failed", "cleanup_verified": True}:
                outcome["cleanup_verified"] = True
            if execution != {"state": "passed", "cleanup_verified": True}:
                raise PermissionError("Offline dispatch did not pass with verified cleanup")
            outcome.update(execution)
        except Exception as exc:
            _publish_once(claims, approval.slack_job + ".result.json",
                          {**outcome, "state": "offline_dispatch_failed", "error": type(exc).__name__,
                           "failure_detail": failure_detail("offline_execution", exc)})
            raise
    _publish_once(claims, approval.slack_job + ".result.json", outcome)
    return outcome
