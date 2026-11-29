import hashlib
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent.worker_control_service import WorkerControlService


class WorkerUpgradeSuggestionsTests(unittest.TestCase):
    def test_signed_request_reads_recent_terminal_slack_outcomes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            key = b"k" * 32
            worker = WorkerControlService(*(str(root / name) for name in ("replay", "stop", "journal")), key)
            self.addCleanup(worker.close)
            for index in range(21):
                job = f"slack-{index:024x}"
                worker.journal.record_admission(job)
                worker.journal.transition(job, "admitted", "running")
                worker.journal.transition(job, "running", "failed" if index == 0 else "passed", excerpt="private")
            worker.journal.record_admission("repl-job")
            worker.journal.transition("repl-job", "admitted", "blocked", excerpt="also private")
            worker.journal.record_admission("slack-queued")

            raw = json.dumps({"action": "suggest", "job_id": None, "nonce": "0" * 32, "timestamp": 10},
                             sort_keys=True, separators=(",", ":")).encode()
            signature = hmac.new(key, b"SWAYZ-CONTROL-V1\0" + raw, hashlib.sha256).hexdigest()
            stopped = worker.stop.is_stopped()
            result = worker.handle(raw, signature, now=10)
            self.assertEqual(result, {"action": "suggest", "development_enabled": False,
                                      "recent_outcomes": {"passed": 20, "failed": 0, "blocked": 0}})
            self.assertEqual(worker.stop.is_stopped(), stopped)
            self.assertEqual(worker.journal.status("slack-queued")[0], "admitted")
            with self.assertRaises(PermissionError):
                worker.handle(raw, signature, now=10)
