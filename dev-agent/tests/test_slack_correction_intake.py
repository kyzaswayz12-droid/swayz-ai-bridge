import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.worker_control_service import WorkerControlService


class SlackCorrectionIntakeTests(unittest.TestCase):
    def test_authenticated_intake_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            path=root/"corrections.db"
            approval_db=root/"approvals.db"
            approval_db.touch()
            ledger=CorrectionLedger(path)
            child="slack-"+"a"*24
            try:
                request=prepare_correction_request(ledger,
                    evidence=TerminalEvidence("slack-"+"b"*24,"c"*64,
                        "test_assertion_failure",True,True,True),
                    child_job=child,base_sha="d"*40,
                    original_context={"description":"Test risk","receipt_sha256":"e"*64,
                        "stop_generation":1,"source_files":{"risk.py":"pass"},
                        "editable_files":["tests/test_risk.py"]},
                    failed_proposal_sha256="f"*64)
            finally:
                ledger.close()
            path.chmod(0o600)
            key=b"k"*32
            service=WorkerControlService(str(root/"replay.db"),str(root/"stop.db"),
                    str(root/"journal.db"),key,approval_db=str(approval_db),
                    approval_owner="U123",approval_channel="C123")
            a={"user":"U123","channel":"C123","event_ts":"1000.001",
               "scope":"development-correction-v1","max_usd_cents":5,
               "request_sha256":request["request_sha256"]}
            def send(nonce,approval=a):
                raw=json.dumps({"action":"approve_correction","job_id":child,
                       "nonce":nonce*32,"timestamp":1000,"approval":approval},
                       sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
                sig=hmac.new(key,b"SWAYZ-CONTROL-V1\0"+raw,hashlib.sha256).hexdigest()
                return service.handle(raw,sig,now=1000)
            try:
                with self.assertRaises(PermissionError):
                    send("1")
                service.correction_db=path
                with self.assertRaises(PermissionError):
                    send("2",{**a,"user":"U999"})
                with self.assertRaises(PermissionError):
                    send("3",{**a,"request_sha256":"0"*64})
                result=send("4")
                self.assertEqual(result["state"],"signed_receipt_recorded")
                self.assertFalse(result["execution_authorised"])
                self.assertTrue(service.stop.is_stopped())
                self.assertIsNone(service.journal.status(child))
                with self.assertRaises(PermissionError):
                    send("5")
            finally:
                service.close()
