import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from agent.worker_control_service import WorkerControlService


class SlackApprovalIntakeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.approvals = root / "approvals.db"
        self.approvals.touch()
        self.key = b"a" * 32
        self.service = WorkerControlService(
            str(root / "replay.db"), str(root / "stop.db"), str(root / "journal.db"),
            self.key, approval_db=str(self.approvals), approval_owner="U123", approval_channel="C123",
        )
        self.addCleanup(self.service.close)
        self.job = "slack-" + hashlib.sha256(b"C123:1000.001").hexdigest()[:24]
        self.approval = dict(user="U123", channel="C123", event_ts="1000.001", thread_ts="1000.001",
                             scope="label-validator-v1", max_usd_cents=5)

    def request(self, action, nonce, **extra):
        raw = json.dumps(dict(action=action, job_id=self.job, timestamp=1000,
                              nonce=nonce * 32, **extra), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return raw, hmac.new(self.key, b"SWAYZ-CONTROL-V1\0" + raw, hashlib.sha256).hexdigest()

    def approve(self, nonce):
        return self.service.handle(*self.request("approve_label_validator", nonce, approval=self.approval), now=1000)

    def test_approval_is_held_and_original_signed_receipt_survives_duplicate(self):
        raw, signature = self.request("approve_label_validator", "a", approval=self.approval)
        self.assertEqual(self.approve("a")["state"], "held")
        self.assertEqual(self.approve("b")["state"], "held")
        self.assertTrue(self.service.stop.is_stopped())
        self.assertIsNone(self.service.journal.status(self.job))
        self.assertEqual(self.service.handle(*self.request("job_status", "c"), now=1000)["state"], "held")
        with sqlite3.connect(self.approvals) as db:
            self.assertEqual(db.execute("SELECT signed_request, signature FROM slack_run_approvals").fetchall(),
                             [(raw, signature)])

    def test_wrong_owner_or_cap_or_stale_event_cannot_create_receipt(self):
        for key, replacement in (("user", "U999"), ("max_usd_cents", 6), ("event_ts", "10.001")):
            with self.subTest(key=key):
                before = self.approval[key]
                self.approval[key] = replacement
                with self.assertRaises(PermissionError):
                    self.approve("d")
                self.approval[key] = before
        self.assertFalse(self.service.approvals.contains(self.job))

    def test_reissued_approval_cannot_change_thread(self):
        self.approve("a")
        self.approval["thread_ts"] = "999.001"
        with self.assertRaisesRegex(PermissionError, "Conflicting approval"):
            self.approve("b")

    def test_development_receipt_is_disabled_by_default(self):
        approval = {**self.approval, "scope": "offline-development-v1", "task": "Add ledger tests"}
        with self.assertRaisesRegex(PermissionError, "intake disabled"):
            self.service.handle(*self.request("approve_development", "a", approval=approval), now=1000)

    def test_development_receipt_stays_bound_to_task_and_out_of_legacy_queue(self):
        from agent.slack_approval import SlackApprovalStore
        from agent.slack_provider_dispatch import find_approval

        self.service.development_approvals = SlackApprovalStore(
            str(self.approvals), "U123", "C123", development=True)
        approval = {**self.approval, "scope": "offline-development-v1", "task": "Add ledger tests"}
        signed = self.request("approve_development", "a", approval=approval)
        self.assertEqual(self.service.handle(*signed, now=1000)["state"], "held")
        with self.assertRaisesRegex(PermissionError, "Conflicting approval"):
            amended = self.request("approve_development", "b", approval={**approval, "task": "Edit ledger"})
            self.service.handle(*amended, now=1000)
        lookup = dict(key=self.key, owner="U123", channel="C123", claims=self.approvals.parent, now=1000)
        self.assertIsNone(find_approval(self.approvals, **lookup))
        stored = find_approval(self.approvals, development=True, **lookup)
        self.assertEqual(stored.task, approval["task"])
        self.assertEqual(stored.receipt_sha256, hashlib.sha256(signed[0]).hexdigest())
        self.assertTrue(self.service.stop.is_stopped())
