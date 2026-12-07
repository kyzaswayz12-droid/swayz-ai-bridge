import hashlib
import hmac
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt, DOMAIN
from agent.correction_outcomes import CorrectionOutcome, record_outcome, outcome_metrics


class CorrectionOutcomeTests(unittest.TestCase):
    def test_reported_pass_is_not_verified_fix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"plans.sqlite"
            ledger = CorrectionLedger(path)
            self.addCleanup(ledger.close)
            evidence = TerminalEvidence("slack-"+"b"*24,"c"*64,"test_assertion_failure",True,True,True)
            context = {"description":"Test risk","receipt_sha256":"a"*64,"stop_generation":1,
                       "source_files":{"risk.py":"pass"},"editable_files":["tests/test_risk.py"]}
            child = "slack-"+"d"*24
            request = prepare_correction_request(ledger,evidence=evidence,child_job=child,
                      base_sha="e"*40,original_context=context,failed_proposal_sha256="f"*64)
            key = b"k"*32
            receipt = {"action":"approve_correction","child_job":child,
                       "request_sha256":request["request_sha256"],"owner":"UABC","channel":"CABC",
                       "event_ts":"1000.000001","timestamp":1001,"nonce":"1"*32,"max_usd_cents":5}
            raw = json.dumps(receipt,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
            sig = hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest()
            accept_receipt(ledger,raw,sig,key=key,owner="UABC",channel="CABC",now=1002)
            outcome = CorrectionOutcome(child,request["request_sha256"],hashlib.sha256(raw).hexdigest(),
                                        "1"*64,"2"*64,"passed",0,True)
            self.assertEqual(outcome_metrics(ledger)["without_outcome"],1)
            for bad in (replace(outcome,cleanup_verified=False),replace(outcome,exit_code=1),
                        replace(outcome,state="running"),replace(outcome,exit_code=False)):
                with self.assertRaises(ValueError):
                    record_outcome(ledger,bad)
            for bad in (replace(outcome,receipt_sha256="0"*64),
                        replace(outcome,corrected_proposal_sha256="f"*64),
                        replace(outcome,execution_evidence_sha256="c"*64)):
                with self.assertRaises(PermissionError):
                    record_outcome(ledger,bad)
            result=record_outcome(ledger,outcome)
            self.assertTrue(result["observation_added"])
            self.assertFalse(result["verified_fix"])
            self.assertFalse(result["reuse_authorised"])
            self.assertFalse(record_outcome(ledger,outcome)["observation_added"])
            with self.assertRaises(PermissionError):
                record_outcome(ledger,replace(outcome,state="failed",exit_code=1))
            self.assertEqual(outcome_metrics(ledger),{"planned":1,"reported_passed":1,
                "reported_failed":0,"reported_blocked":0,"without_outcome":0,
                "verified_fixes":0,"reuse_authorised":False})
