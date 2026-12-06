import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.correction_outcomes import CorrectionOutcome
from agent.signed_correction_approval import DOMAIN
from agent.combined_correction_workflow import OfflineCorrectionWorkflow


def job(n):
    return "slack-"+format(n,"024x")


def digest(n):
    return format(n,"064x")


class CombinedCorrectionWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path=Path(self.directory.name)/"corrections.sqlite"
        self.ledger=CorrectionLedger(self.path)
        self.addCleanup(self.close)
        self.workflow=OfflineCorrectionWorkflow(self.ledger)
        self.context={"description":"Test daily loss","receipt_sha256":"a"*64,
                      "stop_generation":1,"source_files":{"risk.py":"pass"},
                      "editable_files":["tests/test_risk.py"]}
        self.key=b"k"*32

    def close(self):
        self.ledger.close()

    def prepare(self,n,**overrides):
        args=dict(evidence=TerminalEvidence(job(n),digest(100+n),
                  "test_assertion_failure",True,True,True),child_job=job(n+1),
                  base_sha="b"*40,original_context=self.context,
                  failed_proposal_sha256=digest(200+n))
        return self.workflow.prepare(**{**args,**overrides})

    def accept(self,request,n):
        receipt={"action":"approve_correction","child_job":request["child_job"],
                 "request_sha256":request["request_sha256"],"owner":"UABC",
                 "channel":"CABC","event_ts":str(1000+n)+".1",
                 "timestamp":1000+n,"nonce":format(n,"032x"),"max_usd_cents":5}
        raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
        sig=hmac.new(self.key,DOMAIN+raw,hashlib.sha256).hexdigest()
        result=self.workflow.accept(raw,sig,key=self.key,owner="UABC",channel="CABC",now=1001+n)
        self.assertFalse(result["execution_authorised"])
        return hashlib.sha256(raw).hexdigest()

    def observe(self,request,n,receipt,state="failed"):
        outcome=CorrectionOutcome(job(n+1),request["request_sha256"],receipt,
                    digest(201+n),digest(101+n),state,0 if state=="passed" else 1,True)
        result=self.workflow.observe(outcome)
        self.assertFalse(result["verified_fix"])
        return result

    def test_three_failed_corrections_and_restart(self):
        for n in range(1,4):
            request=self.prepare(n)
            self.assertEqual(request["attempt"],n)
            self.assertEqual(request["root_job"],job(1))
            self.assertEqual(request["reservation_usd"],"0.05")
            self.assertFalse(request["execution_authorised"])
            with self.assertRaises(PermissionError):
                self.prepare(n+1)
            receipt=self.accept(request,n)
            self.observe(request,n,receipt)
            self.ledger.close()
            self.ledger=CorrectionLedger(self.path)
            self.workflow=OfflineCorrectionWorkflow(self.ledger)
        with self.assertRaisesRegex(PermissionError,"limit"):
            self.prepare(4)
        self.assertEqual(self.workflow.metrics()["reported_failed"],3)
        self.assertEqual(self.workflow.metrics()["verified_fixes"],0)

    def test_reported_pass_stops_chain(self):
        request=self.prepare(1)
        self.observe(request,1,self.accept(request,1),"passed")
        with self.assertRaises(PermissionError):
            self.prepare(2)

    def test_changed_scope_or_predecessor_evidence_rejected(self):
        request=self.prepare(1)
        self.observe(request,1,self.accept(request,1))
        for change in ({"base_sha":"c"*40},
                       {"original_context":{**self.context,"description":"Different task"}},
                       {"failed_proposal_sha256":digest(999)},
                       {"evidence":TerminalEvidence(job(2),digest(999),
                         "test_assertion_failure",True,True,True)}):
            with self.assertRaises(PermissionError):
                self.prepare(2,**change)
        self.assertEqual(self.workflow.metrics()["planned"],1)
        self.assertEqual(self.prepare(2)["attempt"],2)
