"""Bridge-local TLS authenticated control client. No Docker privileges."""
import hashlib
from .completion_reporting import PROVIDER_FAILURE_MESSAGES
import hmac
import json
import re
import secrets
import stat
import time
from pathlib import Path
import httpx

_ENDPOINT = "https://10.106.0.3:8443/control"
_JOB = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class RemoteControlClient:
    def __init__(self, *, key, ca_file):
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("Invalid control key")
        path = Path(ca_file)
        if path.is_symlink() or not path.is_file():
            raise ValueError("CA certificate required")
        if path.stat().st_mode & 0o022:
            raise ValueError("CA certificate must not be writable by group or others")
        self.key = key
        self.ca_file = str(path)

    def request(self, action, *, job_id=None, task=None, approval=None):
        if action not in ("status", "suggest", "stop", "job_status", "develop", "stage", "approve_label_validator", "approve_development", "approve_correction"):
            raise PermissionError("Unsupported control action")
        if action in ("job_status", "develop", "stage", "approve_label_validator", "approve_development", "approve_correction"):
            if not isinstance(job_id, str) or not _JOB.fullmatch(job_id):
                raise ValueError("Invalid job ID")
        elif job_id is not None:
            raise ValueError("Unexpected job ID")
        if action in ("develop", "stage"):
            if not isinstance(task, str) or not 1 <= len(task.strip()) <= 400:
                raise ValueError("Invalid development task")
        elif task is not None:
            raise ValueError("Unexpected task")
        payload = {"action": action, "job_id": job_id,
                   "nonce": secrets.token_hex(16), "timestamp": int(time.time())}
        if action in ("develop", "stage"):
            payload["task"] = task.strip()
        if action in ("approve_label_validator", "approve_development", "approve_correction"):
            if not isinstance(approval, dict):
                raise ValueError("Slack approval required")
            payload["approval"] = approval
        elif approval is not None:
            raise ValueError("Unexpected Slack approval")
        body = json.dumps(payload,
                          sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        if len(body) > 1024:
            raise ValueError("Control request exceeds size limit")
        signature = hmac.new(self.key, b"SWAYZ-CONTROL-V1\0" + body,
                             hashlib.sha256).hexdigest()
        with httpx.Client(verify=self.ca_file, trust_env=False, timeout=5,
                          follow_redirects=False) as client:
            response = client.post(_ENDPOINT, content=body,
                                   headers={"Content-Type": "application/json",
                                            "X-Swayz-Signature": signature})
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, dict) or data.get("action") != action:
            raise ValueError("Unexpected control response")
        if action in ("status", "stop") and type(data.get("stopped")) is not bool:
            raise ValueError("Invalid worker stop state")
        if action == "job_status" and (data.get("job_id") != job_id or
                                       data.get("state") not in ({"not_found", "held", "queued", "claimed", "done", "admitted", "running", "passed", "failed", "blocked"} | PROVIDER_FAILURE_MESSAGES.keys())):
            raise ValueError("Invalid worker job state")
        if action == "job_status" and "review_patch" in data:
            review = data["review_patch"]
            if (data["state"] != "passed" or data.get("cleanup_verified") is not True
                    or not isinstance(review, dict) or set(review) != {"base_sha", "patch"}
                    or not isinstance(review["base_sha"], str) or not re.fullmatch(r"[a-f0-9]{40}", review["base_sha"])
                    or not isinstance(review["patch"], str) or not 0 < len(review["patch"].encode("utf-8")) <= 3000):
                raise ValueError("Invalid worker review patch")
        if action == "develop" and (data.get("job_id") != job_id or data.get("state") != "queued"):
            raise ValueError("Development admission not confirmed")
        if action in ("stage", "approve_label_validator", "approve_development") and (data.get("job_id") != job_id or data.get("state") != "held"):
            raise ValueError("Held staging not confirmed")
        if action == "approve_correction" and (data.get("job_id") != job_id or data.get("state") != "receipt_pending_privileged_verification" or data.get("request_sha256") != approval.get("request_sha256") or data.get("execution_authorised") is not False):
            raise ValueError("Correction receipt not confirmed")
        return data
