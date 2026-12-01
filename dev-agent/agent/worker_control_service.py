"""Offline control-service core. No network listener or Docker access.

The API adapter must enforce TLS and call the authenticator before dispatch.
"""
from .control_authentication import ControlAuthenticator
from .emergency_stop import EmergencyStop
from .worker_journal import WorkerJournal
from pathlib import Path
from .slack_approval import SlackApprovalStore
from .slack_provider_status import read_failure, read_failure_detail, read_review_patch


class WorkerControlService:
    def __init__(self, replay_path, stop_path, journal_path, key, *, task_db=None, job_db=None, held_db=None,
                 approval_db=None, approval_owner=None, approval_channel=None,
                 development_approvals_enabled=False):
        self.approvals = (SlackApprovalStore(approval_db, approval_owner, approval_channel)
                          if approval_db is not None else None)
        if development_approvals_enabled and self.approvals is None:
            raise PermissionError("Development approvals require an approval database and owner")
        self.development_approvals = (SlackApprovalStore(
            approval_db, approval_owner, approval_channel, development=True)
            if development_approvals_enabled else None)
        self.auth = ControlAuthenticator(replay_path, key)
        self.stop = EmergencyStop(stop_path)
        self.journal = WorkerJournal(journal_path)
        self.task_db = task_db
        self.job_db = job_db
        self.held_db = held_db
        self.stop_path = stop_path

    def handle(self, raw, signature, *, now=None):
        request = self.auth.verify(raw, signature, now=now)
        action = request["action"]
        if action == "stop":
            self.stop.stop()
            return {"action": "stop", "stopped": True}
        if action == "status":
            return {"action": "status", "stopped": self.stop.is_stopped(),
                    "worker_health": "not_verified"}
        if action == "suggest":
            return {"action": "suggest", "recent_outcomes": self.journal.recent_slack_outcomes(),
                    "development_enabled": self.development_approvals is not None}
        if action in ("approve_label_validator", "approve_development"):
            store = self.development_approvals if action == "approve_development" else self.approvals
            if store is None:
                raise PermissionError("Slack approval intake disabled")
            store.register(request, raw, signature)
            return {"action": action, "job_id": request["job_id"], "state": "held"}
        if action == "stage":
            if not self.held_db or not self.task_db:
                raise PermissionError("Held task staging not configured")
            from datetime import datetime, timezone
            from .held_task_staging import stage_held_task
            result = stage_held_task(
                held_db=self.held_db, executable_db=self.task_db,
                job_id=request["job_id"], task=request["task"],
                now=datetime.now(timezone.utc))
            return {"action": "stage", **result}
        if action == "develop":
            if not self.task_db or not self.job_db:
                raise PermissionError("Development intake not configured")
            from datetime import datetime, timezone
            from .development_task_intake import submit_verified_task
            job_id = submit_verified_task(
                db_path=self.task_db, job_db=self.job_db,
                control_db=self.stop_path, job_id=request["job_id"],
                task=request["task"], now=datetime.now(timezone.utc))
            return {"action": "develop", "job_id": job_id, "state": "queued"}
        if action == "job_status":
            record = self.journal.status(request["job_id"])
            state = record[0] if record else "not_found"
            if state == "not_found" and self.task_db:
                from .development_task_intake import DevelopmentTaskQueue
                queued = DevelopmentTaskQueue(self.task_db).get(request["job_id"])
                if queued is not None:
                    state = queued["state"]
            if state == "not_found" and self.held_db:
                import sqlite3
                with sqlite3.connect("file:" + str(Path(self.held_db).resolve()) + "?mode=ro", uri=True) as db:
                    held = db.execute("SELECT state FROM held_tasks WHERE job_id=?", (request["job_id"],)).fetchone()
                if held is not None:
                    state = held[0]
            if state == "not_found" and any(
                    store is not None and store.contains(request["job_id"])
                    for store in (self.approvals, self.development_approvals)):
                state = "held"
            if state not in ("passed", "failed", "blocked") and any(
                    store is not None and store.contains(request["job_id"])
                    for store in (self.approvals, self.development_approvals)):
                failure = read_failure(request["job_id"])
                if failure:
                    result = {"action": action, "job_id": request["job_id"], "state": failure}
                    detail = read_failure_detail(request["job_id"], failure)
                    if detail is not None:
                        result["failure_detail"] = detail
                    return result
            result = {"action": "job_status", "job_id": request["job_id"], "state": state}
            if record is not None and state in ("failed", "blocked"):
                exit_code = record[1]
                code = f"exit_{exit_code}" if type(exit_code) is int and 0 <= exit_code <= 255 else state
                result["failure_detail"] = {"stage": "offline_execution", "code": code}
            # The supervised worker records a pass with exit code 0 only after cleanup.
            if record is not None and record[:2] == ("passed", 0):
                result["cleanup_verified"] = True
                if self.development_approvals is not None and self.development_approvals.contains(request["job_id"]):
                    review_patch = read_review_patch(request["job_id"])
                    if review_patch is not None:
                        result["review_patch"] = review_patch
            return result
        raise PermissionError("Unsupported control operation")

    def close(self):
        self.journal.close()
        self.stop.close()
        self.auth.close()
