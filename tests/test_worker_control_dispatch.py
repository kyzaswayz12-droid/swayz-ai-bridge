import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from app.core import Store, Reply, Ignore
from app.worker_control_dispatch import dispatch_bridge_control


class WorkerControlDispatchTests(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(allowed_channel="C1", allowed_users={"U1"})
        self.store = Store()
        self.client = Mock()
        self.payload = {"type": "event_callback", "event": {
            "type": "message", "user": "U1", "channel": "C1",
            "ts": "123.1", "text": "swayz status"}}

    def tearDown(self):
        self.store.close()

    def dispatch(self):
        return dispatch_bridge_control(self.payload, self.settings, self.store,
                                       1000, remote_client=self.client)

    def test_status_confirmed(self):
        self.client.request.return_value = {"action": "status", "stopped": True}
        self.assertIn("ENGAGED", self.dispatch().text)

    def test_job_lookup_shows_failure_detail(self):
        self.payload["event"]["text"] = "swayz job example"
        self.client.request.return_value = {"action": "job_status", "job_id": "example", "state": "failed",
                                            "failure_detail": {"stage": "offline_execution", "code": "exit_1"}}
        self.assertIn("Stage: offline execution. Code: exit_1.", self.dispatch().text)

    def test_suggest_uses_live_counts_and_replies_in_the_same_thread(self):
        self.payload["event"].update(text="swayz suggest", thread_ts="123.0")
        self.client.request.return_value = {
            "action": "suggest", "development_enabled": True,
            "recent_outcomes": {"passed": 3, "failed": 1, "blocked": 1},
        }
        reply = self.dispatch()
        self.assertEqual((reply.channel, reply.thread_ts), ("C1", "123.0"))
        self.assertIn("3 passed, 1 failed, 1 blocked", reply.text)
        self.assertIn("why each job was blocked", reply.text)
        self.assertIn("first failing test", reply.text)
        self.assertIsInstance(self.dispatch(), Ignore)
        self.client.request.assert_called_once_with("suggest", job_id=None)

    def test_suggest_rejects_untrusted_counts(self):
        self.payload["event"]["text"] = "swayz suggest"
        self.client.request.return_value = {
            "action": "suggest", "development_enabled": True,
            "recent_outcomes": {"passed": 21, "failed": 0, "blocked": 0},
        }
        self.assertEqual(self.dispatch().text, "Worker upgrade suggestions are unavailable.")

    def test_stop_confirmed(self):
        self.payload["event"]["text"] = "swayz stop"
        self.client.request.return_value = {"action": "stop", "stopped": True}
        self.assertIn("stop recorded", self.dispatch().text)

    def test_stop_not_confirmed(self):
        self.payload["event"]["text"] = "swayz stop"
        self.client.request.return_value = {"action": "stop", "stopped": False}
        self.assertIn("NOT confirmed", self.dispatch().text)

    def test_network_error_not_confirmed(self):
        self.client.request.side_effect = TimeoutError()
        self.assertIn("NOT confirmed", self.dispatch().text)

    def test_unauthorised_user_no_call(self):
        self.payload["event"]["user"] = "U2"
        self.assertIsInstance(self.dispatch(), Ignore)
        self.client.request.assert_not_called()

    def test_duplicate_event_no_second_call(self):
        self.client.request.return_value = {"action": "status", "stopped": True}
        self.dispatch()
        self.assertIsInstance(self.dispatch(), Ignore)
        self.assertEqual(self.client.request.call_count, 1)

    def test_develop_queues_with_stable_event_id(self):
        self.payload["event"]["text"] = "swayz develop Fix unit tests"
        import hashlib
        job_id = "slack-" + hashlib.sha256(b"C1:123.1").hexdigest()[:24]
        self.client.request.return_value = {"action": "develop", "job_id": job_id, "state": "queued"}
        self.assertIn(job_id, self.dispatch().text)
        self.client.request.assert_called_once_with("develop", job_id=job_id, task="Fix unit tests")

    def test_develop_unconfirmed_fails_closed(self):
        self.payload["event"]["text"] = "swayz develop Fix unit tests"
        self.client.request.return_value = {"action": "develop", "job_id": "wrong", "state": "queued"}
        self.assertIn("NOT confirmed", self.dispatch().text)

    def test_disconnected_mode(self):
        self.assertIn("not connected", dispatch_bridge_control(
            self.payload, self.settings, self.store, 1000).text)

    def test_stage_held_with_stable_event_id(self):
        self.payload["event"]["text"] = "swayz stage Offline smoke test"
        import hashlib
        job_id = "slack-" + hashlib.sha256(b"C1:123.1").hexdigest()[:24]
        self.client.request.return_value = {"action": "stage", "job_id": job_id, "state": "held"}
        reply = self.dispatch()
        self.assertIn("held", reply.text)
        self.assertIn(job_id, reply.text)
        self.client.request.assert_called_once_with("stage", job_id=job_id, task="Offline smoke test")

    def test_stage_wrong_response_fails_closed(self):
        self.payload["event"]["text"] = "swayz stage Offline smoke test"
        self.client.request.return_value = {"action": "stage", "job_id": "wrong", "state": "held"}
        self.assertIn("NOT confirmed", self.dispatch().text)

    def test_stage_unauthorised_user_rejected(self):
        self.payload["event"]["text"] = "swayz stage Offline smoke test"
        self.payload["event"]["user"] = "U2"
        self.assertIsInstance(self.dispatch(), Ignore)
        self.client.request.assert_not_called()
