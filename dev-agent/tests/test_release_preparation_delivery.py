import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch,Mock
from agent.release_preparation import prepare_proposal
from agent.release_notification_outbox import NotificationOutbox
from agent.release_slack_delivery import build_sender,deliver_pending

class PreparationTests(unittest.TestCase):
    def setUp(self):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,"w") as z:
            z.writestr("agent/example.py",b"pass")
        self.archive=stream.getvalue()
        self.policy=dict(host="droplet-2",target="development-agent",commit="a"*40,
            current_commit="b"*40,ci_run_id=99,now=1000,approved_files=frozenset({"agent/example.py"}))
    @patch("agent.release_preparation.verify_ci",return_value={"run_id":99})
    @patch("agent.release_preparation.build_archive")
    def test_unsigned_proposal(self,build,ci):
        build.return_value=self.archive
        proposal,data=prepare_proposal(Mock(),**self.policy)
        self.assertEqual(data,self.archive)
        self.assertFalse(proposal["execution_authorised"])
        self.assertEqual(ci.call_count,2)
    @patch("agent.release_preparation.verify_ci",return_value={})
    @patch("agent.release_preparation.build_archive")
    def test_inventory_rejected(self,build,ci):
        build.return_value=self.archive
        self.policy["approved_files"]=frozenset({"agent/other.py"})
        with self.assertRaises(PermissionError):
            prepare_proposal(Mock(),**self.policy)

class DeliveryTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.box=NotificationOutbox(Path(folder.name)/"outbox.sqlite3",channel="CARM")
        self.addCleanup(self.box.close)
    def test_dedup_and_delivery(self):
        self.box._queue({"review":"test"},"message",1100)
        self.box._queue({"review":"test"},"message",1100)
        send=Mock(return_value=True)
        self.assertEqual(self.box.deliver_one(send,now=1000)["state"],"sent")
        self.assertIsNone(self.box.deliver_one(send,now=1000))
        send.assert_called_once_with("CARM","message")
    def test_ambiguous_not_retried(self):
        self.box._queue({"review":"test"},"message",1100)
        send=Mock(side_effect=OSError)
        self.assertEqual(self.box.deliver_one(send,now=1000)["state"],"delivery_unconfirmed")
        self.assertIsNone(self.box.deliver_one(send,now=1000))
    def test_expired_not_delivered(self):
        self.box._queue({"review":"test"},"message",1000)
        send=Mock()
        self.assertIsNone(self.box.deliver_one(send,now=1000))
        send.assert_not_called()
    def test_disabled_default(self):
        self.assertIsNone(build_sender({}))
        self.assertEqual(deliver_pending({},now=1000),{"state":"disabled"})
