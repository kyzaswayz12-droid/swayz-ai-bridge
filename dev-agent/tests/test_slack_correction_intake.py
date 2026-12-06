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
            inbox=root/"incoming.db"
            inbox.touch()
            inbox.chmod(0o600)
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
                service.correction_db=inbox
                with self.assertRaises(PermissionError):
                    send("2",{**a,"user":"U999"})
                result=send("4")
                self.assertEqual(result["state"],"receipt_pending_privileged_verification")
                self.assertFalse(result["execution_authorised"])
                self.assertTrue(service.stop.is_stopped())
                self.assertIsNone(service.journal.status(child))
                from agent.correction_receipt_inbox import transfer_receipt
                import sqlite3
                with sqlite3.connect(inbox) as db:
                    self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                                     [("incoming_correction_receipts",)])
                ledger=CorrectionLedger(path)
                try:
                    from unittest.mock import patch
                    from os import stat_result
                    # Fixture ownership substitutes for the provisioned root boundary.
                    real_stat=Path.stat
                    def root_stat(p,*args,**kwargs):
                        info=real_stat(p,*args,**kwargs)
                        if p==path or p in path.parents:
                            fields=list(info)
                            fields[0]=info.st_mode & ~0o022
                            fields[4]=0
                            return stat_result(fields)
                        return info
                    with patch("agent.correction_receipt_inbox.os.geteuid",return_value=0), patch.object(Path,"stat",root_stat):
                        result=transfer_receipt(inbox,ledger,child_job=child,key=key,
                                               owner="U123",channel="C123",now=1000)
                        self.assertEqual(result["state"],"signed_receipt_recorded")
                        with self.assertRaises(PermissionError):
                            transfer_receipt(inbox,ledger,child_job=child,key=key,
                                             owner="U123",channel="C123",now=1000)
                finally:
                    ledger.close()
                with self.assertRaises(PermissionError):
                    send("5")
            finally:
                service.close()
