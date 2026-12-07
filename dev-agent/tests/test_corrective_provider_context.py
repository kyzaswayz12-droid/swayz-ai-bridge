import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.corrective_provider_context import build_context
from agent.development_provider_context import encode_development_context, DevelopmentContextTooLarge


class CorrectiveProviderContextTests(unittest.TestCase):
    def test_original_and_failed_proposal_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=CorrectionLedger(Path(directory)/"plans.db")
            self.addCleanup(ledger.close)
            original={"description":"Test daily loss","receipt_sha256":"a"*64,
                      "stop_generation":1,"source_files":{"risk.py":"pass"},
                      "editable_files":["tests/test_risk.py"]}
            failed={"base_sha":"b"*40,"branch":"agent/test-risk",
                    "changes":[{"path":"tests/test_risk.py","content":"peak = 2000"}]}
            failed["proposal_sha256"]=hashlib.sha256(json.dumps(failed,sort_keys=True,
                separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()
            request=prepare_correction_request(ledger,
                evidence=TerminalEvidence("slack-"+"c"*24,"d"*64,
                   "test_assertion_failure",True,True,True),
                child_job="slack-"+"e"*24,base_sha="b"*40,original_context=original,
                failed_proposal_sha256=failed["proposal_sha256"])
            result=build_context(request,original,failed,receipt_sha256="f"*64,stop_generation=2)
            context=result["context"]
            self.assertEqual(context["description"],original["description"])
            self.assertEqual(context["source_files"],original["source_files"])
            self.assertEqual(context["editable_files"],original["editable_files"])
            self.assertEqual(context["correction"]["failed_files"],{"tests/test_risk.py":"peak = 2000"})
            self.assertEqual(context["receipt_sha256"],"f"*64)
            self.assertEqual(context["stop_generation"],2)
            self.assertFalse(result["execution_authorised"])
            self.assertEqual(result["provider_calls"],0)
            self.assertLessEqual(Decimal(result["estimated_reservation_usd"]),Decimal("0.05"))
            self.assertEqual(result["context_sha256"],hashlib.sha256(
                encode_development_context(context).encode("ascii")).hexdigest())
            with self.assertRaises(PermissionError):
                build_context(request,{**original,"description":"Different task"},failed,
                              receipt_sha256="f"*64,stop_generation=2)
            with self.assertRaises(PermissionError):
                build_context(request,original,{**failed,"changes":[{"path":"tests/test_risk.py","content":"tampered"}]},
                              receipt_sha256="f"*64,stop_generation=2)
            with self.assertRaises(PermissionError):
                build_context({**request,"failure_evidence_sha256":"0"*64},original,failed,
                              receipt_sha256="f"*64,stop_generation=2)
            with self.assertRaises(ValueError):
                encode_development_context({**context,"correction":{**context["correction"],
                    "failed_files":{"risk.py":"outside scope"}}})
            with self.assertRaises(DevelopmentContextTooLarge):
                encode_development_context({**context,"correction":{**context["correction"],
                    "failed_files":{"tests/test_risk.py":"x"*4096}}})
