import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request


class StructuredCorrectionRequestTests(unittest.TestCase):
    def test_bound_request_and_no_execution_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = CorrectionLedger(Path(directory)/"plans.sqlite")
            self.addCleanup(ledger.close)
            context = {"description":"Test daily loss threshold",
                       "receipt_sha256":"a"*64,"stop_generation":1,
                       "source_files":{"risk.py":"private source"},
                       "editable_files":["tests/test_risk.py"]}
            evidence = TerminalEvidence("slack-"+"b"*24,"c"*64,
                                        "test_assertion_failure",True,True,True)
            args = dict(evidence=evidence,child_job="slack-"+"d"*24,
                        base_sha="e"*40,original_context=context,
                        failed_proposal_sha256="f"*64)
            for bad in (dict(base_sha="bad"),dict(failed_proposal_sha256="bad"),
                        dict(original_context={**context,"editable_files":["../bad.py"]})):
                with self.assertRaises(ValueError):
                    prepare_correction_request(ledger,**{**args,**bad})
            for bad in (replace(evidence,cleanup_verified=False),
                        replace(evidence,security_verified=False),
                        replace(evidence,budget_reconciled=False),
                        replace(evidence,category="possible_assertion_failure")):
                with self.assertRaises(PermissionError):
                    prepare_correction_request(ledger,**{**args,"evidence":bad})
            result=prepare_correction_request(ledger,**args)
            self.assertEqual(result["attempt"],1)
            self.assertEqual(result["max_attempts"],3)
            self.assertEqual(result["reservation_usd"],"0.05")
            self.assertEqual(result["failure_evidence_sha256"],evidence.evidence_sha256)
            self.assertEqual(result["failed_proposal_sha256"],"f"*64)
            self.assertEqual(result["editable_files"],context["editable_files"])
            self.assertFalse(result["execution_authorised"])
            self.assertEqual(result["provider_calls"],0)
            self.assertNotIn("private source",str(result))
            digest=result.pop("request_sha256")
            canonical=json.dumps(result,sort_keys=True,separators=(",",":"),ensure_ascii=True)
            self.assertEqual(digest,hashlib.sha256(canonical.encode("ascii")).hexdigest())
            with self.assertRaises(PermissionError):
                prepare_correction_request(ledger,**args)
