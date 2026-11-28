import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.completion_reporting import slack_job_id
from app.core import Ignore, Store
from app.worker_control_dispatch import dispatch_bridge_control


class SlackApprovalDispatchTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)
        self.settings = SimpleNamespace(allowed_channel="C123", allowed_users={"U123"})
        self.event = dict(type="message", user="U123", channel="C123", ts="1000.001",
                          thread_ts="900.002", text="swayz approve label-validator usd0.05")
        self.job = slack_job_id("C123", "1000.001")
        self.client = Mock()
        self.client.request.return_value = {"action": "approve_label_validator", "job_id": self.job, "state": "held"}

    def dispatch(self, enabled="1"):
        with patch.dict("os.environ", {"SWAYZ_SLACK_APPROVAL_INTAKE_ENABLED": enabled}):
            return dispatch_bridge_control(
                {"type": "event_callback", "event": self.event}, self.settings, self.store,
                1000, remote_client=self.client,
            )

    def test_exact_command_forwards_one_scoped_approval_in_original_thread(self):
        reply = self.dispatch()
        self.assertIn(self.job, reply.text)
        self.assertEqual(reply.thread_ts, "900.002")
        self.client.request.assert_called_once_with("approve_label_validator", job_id=self.job, approval={
            "channel": "C123", "user": "U123", "event_ts": "1000.001", "thread_ts": "900.002",
            "scope": "label-validator-v1", "max_usd_cents": 5,
        })
        self.assertIsInstance(self.dispatch(), Ignore)

    def test_plain_submission_does_not_authorise_approval(self):
        self.event["text"] = "swayz stage label-validator"
        self.dispatch()
        self.client.request.assert_called_once_with("stage", job_id=self.job, task="label-validator")

    def test_disallowed_identity_and_changed_cap_are_rejected(self):
        self.event["user"] = "U999"
        self.assertIsInstance(self.dispatch(), Ignore)
        self.event["user"] = "U123"
        self.event["text"] = "swayz approve label-validator usd0.06"
        self.assertIsInstance(self.dispatch(), Ignore)
        self.client.request.assert_not_called()

    def test_disabled_intake_does_not_forward(self):
        self.assertIn("disabled", self.dispatch(enabled="0").text)
        self.client.request.assert_not_called()

    def test_run_binds_description_to_the_signed_approval_path(self):
        task = "Add regression tests to the paper ledger."
        self.event["text"] = "swayz run " + task
        self.client.request.return_value = {"action": "approve_development", "job_id": self.job, "state": "held"}
        with patch.dict("os.environ", {"SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED": "1"}):
            reply = self.dispatch()
        self.assertIn(self.job, reply.text)
        self.assertEqual(reply.thread_ts, "900.002")
        self.client.request.assert_called_once_with("approve_development", job_id=self.job, approval={
            "channel": "C123", "user": "U123", "event_ts": "1000.001", "thread_ts": "900.002",
            "scope": "offline-development-v1", "max_usd_cents": 5, "task": task,
        })
