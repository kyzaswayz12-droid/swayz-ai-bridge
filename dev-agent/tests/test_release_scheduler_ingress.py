import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
from agent.release_scheduler import run_preparation
from agent.release_notification_scheduler import run
from agent.release_notification_publish import publish_record
from agent.release_notification_ingress import import_review

class SchedulerTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.policy={"enabled":True,"host":"droplet-2","target":"development-agent",
                     "commit":"a"*40,"current_commit":"b"*40,"ci_run_id":99,
                     "approved_files":["agent/example.py"]}
    @patch("agent.release_scheduler.prepare_proposal")
    def test_duplicate_claim(self,prepare):
        prepare.return_value=({"state":"awaiting_independent_review","release_sha256":"a"*64},b"archive")
        self.assertEqual(run_preparation(self.policy,Mock(),self.root,now=1000)["state"],"awaiting_independent_review")
        self.assertEqual(run_preparation(self.policy,Mock(),self.root,now=1001)["state"],"already_claimed")
        prepare.assert_called_once()
    @patch("agent.release_scheduler.prepare_proposal",side_effect=OSError)
    def test_interrupted_claim_not_retried(self,prepare):
        with self.assertRaises(OSError):
            run_preparation(self.policy,Mock(),self.root,now=1000)
        self.assertEqual(run_preparation(self.policy,Mock(),self.root,now=1001)["state"],"already_claimed")
    def test_disabled_policy(self):
        self.policy["enabled"]=False
        with self.assertRaises(PermissionError):
            run_preparation(self.policy,Mock(),self.root,now=1000)
    @patch("agent.release_notification_scheduler.os.geteuid",return_value=0)
    def test_notification_root_rejected(self,uid):
        with self.assertRaises(PermissionError):
            run()
    @patch("agent.release_notification_publish.os.geteuid",return_value=1001)
    def test_unprivileged_publisher_rejected(self,uid):
        with self.assertRaises(PermissionError):
            publish_record("review.json",{})
    @patch("agent.release_notification_publish.os.geteuid",return_value=0)
    def test_arbitrary_publication_name_rejected(self,uid):
        with self.assertRaises(PermissionError):
            publish_record("../other.json",{})
    @patch("agent.release_notification_ingress.Path.exists",return_value=True)
    @patch("agent.release_notification_ingress.read_fixed",return_value=b'{"invalid":true}')
    def test_malformed_inbox_rejected(self,read,exists):
        outbox=Mock()
        with self.assertRaises(PermissionError):
            import_review(outbox,now=1000)
        outbox.queue_review.assert_not_called()
