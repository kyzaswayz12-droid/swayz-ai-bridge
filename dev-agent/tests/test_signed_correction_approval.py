import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt, DOMAIN


class SignedCorrectionApprovalTests(unittest.TestCase):
    def test_receipt_binding_and_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"plans.sqlite"
            ledger=CorrectionLedger(path)
            self.addCleanup(ledger.close)
            evidence=TerminalEvidence("slack-"+"b"*24,"c"*64,"test_assertion_failure",True,True,True)
            context={"description":"Test risk","receipt_sha256":"a"*64,"stop_generation":1,
                     "source_files":{"risk.py":"pass"},"editable_files":["tests/test_risk.py"]}
            args=dict(evidence=evidence,child_job="slack-"+"d"*24,base_sha="e"*40,
                      original_context=context,failed_proposal_sha256="f"*64)
            request=prepare_correction_request(ledger,**args)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT request_sha256 FROM correction_requests").fetchone()[0],
                                 request["request_sha256"])
            key=b"k"*32
            receipt={"action":"approve_correction","child_job":args["child_job"],
                     "request_sha256":request["request_sha256"],"owner":"UABC","channel":"CABC",
                     "event_ts":"1000.000001","timestamp":1001,"nonce":"1"*32,"max_usd_cents":5}
            def submit(doc, *, now=1002, signing_key=key):
                raw=json.dumps(doc,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
                sig=hmac.new(signing_key,DOMAIN+raw,hashlib.sha256).hexdigest()
                return accept_receipt(ledger,raw,sig,key=key,owner="UABC",channel="CABC",now=now)
            for change in ({"owner":"UOTHER"},{"channel":"COTHER"},{"max_usd_cents":6},
                           {"request_sha256":"0"*64},{"child_job":"slack-"+"0"*24},
                           {"event_ts":"1003.000001"},{"timestamp":1003}):
                with self.assertRaises(PermissionError):
                    submit({**receipt,**change})
            with self.assertRaises(PermissionError):
                submit(receipt,now=1200)
            with self.assertRaises(PermissionError):
                submit(receipt,signing_key=b"x"*32)
            result=submit(receipt)
            self.assertEqual(result["state"],"signed_receipt_recorded")
            self.assertFalse(result["execution_authorised"])
            self.assertEqual(result["provider_calls"],0)
            with self.assertRaises(PermissionError):
                submit({**receipt,"nonce":"2"*32})
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM correction_receipts").fetchone()[0],1)

    def test_failed_persistence_does_not_leave_partial_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=CorrectionLedger(Path(directory)/"plans.sqlite")
            self.addCleanup(ledger.close)
            evidence=TerminalEvidence("slack-"+"b"*24,"c"*64,"test_assertion_failure",True,True,True)
            def fail(db,plan):
                raise RuntimeError("synthetic failure")
            with self.assertRaises(RuntimeError):
                ledger.plan(evidence,"slack-"+"d"*24,persist_request=fail)
            self.assertEqual(ledger.db.execute("SELECT COUNT(*) FROM correction_plans").fetchone()[0],0)
