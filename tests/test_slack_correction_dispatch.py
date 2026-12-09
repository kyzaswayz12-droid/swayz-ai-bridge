import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from app.core import Store, Ignore
from app.worker_control_dispatch import dispatch_bridge_control


class SlackCorrectionDispatchTests(unittest.TestCase):
    def test_scoped_approval_and_default_deny(self):
        store=Store()
        self.addCleanup(store.close)
        child="slack-"+"a"*24
        digest="b"*64
        event={"type":"message","user":"U123","channel":"C123","ts":"1000.001",
               "text":f"swayz approve correction {child} {digest} usd0.05"}
        settings=SimpleNamespace(allowed_channel="C123",allowed_users={"U123"})
        client=Mock()
        client.request.return_value={"action":"approve_correction","job_id":child,
              "request_sha256":digest,"state":"receipt_pending_privileged_verification","execution_authorised":False}
        def dispatch(flag):
            with patch.dict("os.environ",{"SWAYZ_SLACK_CORRECTION_INTAKE_ENABLED":flag}):
                return dispatch_bridge_control({"type":"event_callback","event":event},
                      settings,store,1000,remote_client=client)
        self.assertIn("disabled",dispatch("0").text)
        client.request.assert_not_called()
        event["ts"]="1000.002"
        event["user"]="U999"
        self.assertIsInstance(dispatch("1"),Ignore)
        event["user"]="U123"
        original=event["text"]
        event["text"]=original.replace("usd0.05","usd0.06")
        self.assertIsInstance(dispatch("1"),Ignore)
        event["text"]=original
        self.assertIn("Execution remains disabled",dispatch("1").text)
        client.request.assert_called_once_with("approve_correction",job_id=child,approval={
           "user":"U123","channel":"C123","event_ts":"1000.002","request_sha256":digest,
           "scope":"development-correction-v1","max_usd_cents":5})
        self.assertIsInstance(dispatch("1"),Ignore)
