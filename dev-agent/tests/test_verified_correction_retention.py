import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt, DOMAIN
from agent.corrective_provider_context import build_context
from agent.verified_correction_retention import digest, retain_candidate
from agent.signed_handoff import sign_manifest_job
from agent.test_jobs import TestJob
from agent.executor_terminal_evidence import sign_terminal


class VerifiedCorrectionRetentionTests(unittest.TestCase):
    def test_exact_tested_candidate_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger=CorrectionLedger(Path(directory)/"plans.db")
            self.addCleanup(ledger.close)
            child="slack-"+"a"*24
            base="b"*40
            original={"description":"Test daily loss","receipt_sha256":"c"*64,
                      "stop_generation":1,"source_files":{"risk.py":"pass"},
                      "editable_files":["tests/test_risk.py"]}
            failed={"base_sha":base,"branch":"agent/failed",
                    "changes":[{"path":"tests/test_risk.py","content":"peak = 2000"}]}
            failed["proposal_sha256"]=digest(failed)
            request=prepare_correction_request(ledger,
                evidence=TerminalEvidence("slack-"+"d"*24,"e"*64,
                    "test_assertion_failure",True,True,True),
                child_job=child,base_sha=base,original_context=original,
                failed_proposal_sha256=failed["proposal_sha256"])
            control_key=b"c"*32
            receipt={"action":"approve_correction","child_job":child,
                "request_sha256":request["request_sha256"],"owner":"U123",
                "channel":"C123","event_ts":"1000.001","timestamp":1001,
                "nonce":"1"*32,"max_usd_cents":5}
            raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
            accept_receipt(ledger,raw,hmac.new(control_key,DOMAIN+raw,hashlib.sha256).hexdigest(),
                key=control_key,owner="U123",channel="C123",now=1002)
            receipt_sha=hashlib.sha256(raw).hexdigest()
            context=build_context(request,original,failed,receipt_sha256=receipt_sha,
                                  stop_generation=1)["context"]
            proposal={"base_sha":base,"branch":"agent/corrected",
                      "changes":[{"path":"tests/test_risk.py","content":"peak = 1000"}]}
            proposal["proposal_sha256"]=digest(proposal)
            baseline={"risk.py":b"pass"}
            expected={p:hashlib.sha256(v).hexdigest() for p,v in
                      {**baseline,"tests/test_risk.py":b"peak = 1000"}.items()}
            manifest={"provider_job":"fixture","proposal_sha256":proposal["proposal_sha256"],
                      "development_context_sha256":digest(context),"expected_hashes":expected,
                      "patch_sha256":"f"*64}
            key=b"k"*32
            signed,sig=sign_manifest_job(TestJob(child,"kyzaswayz12-droid/swayz-ai-bridge",
                                                base,"python-unittest"),digest(manifest),key)
            execution={"job_id":child,"expected_commit_sha":base,"expected_manifest":digest(manifest),
                       "expected_hashes":expected,"scoped":True,"provider":"none","request_id":None,
                       "raw_hex":signed.hex(),"signature":sig,"image_digest":"sha256:"+"1"*64}
            terminal={"job_id":child,"manifest_sha256":digest(manifest),"commit_sha":base,
                      "image_digest":execution["image_digest"],"request_sha256":digest(execution),
                      "state":"passed","cleanup_verified":True,"docker_executed":True}
            envelope=sign_terminal(terminal,key)
            args=dict(request=request,original_context=original,corrective_context=context,
                      proposal=proposal,baseline=baseline,manifest=manifest,
                      executor_request=execution,terminal_envelope=envelope,
                      executor_key=key,receipt_sha256=receipt_sha)
            for change in ({"executor_key":b"x"*32},
                {"manifest":{**manifest,"expected_hashes":{}}},
                {"terminal_envelope":sign_terminal({**terminal,"state":"failed"},key)},
                {"receipt_sha256":"0"*64},
                {"proposal":{**proposal,"changes":[{"path":"tests/test_risk.py","content":"other"}]}}):
                with self.assertRaises((PermissionError,ValueError)):
                    retain_candidate(ledger,**{**args,**change})
            result=retain_candidate(ledger,**args)
            self.assertEqual(result["state"],"authenticated_test_pass_candidate")
            self.assertTrue(result["observation_added"])
            self.assertFalse(result["semantic_fix_verified"])
            self.assertFalse(result["reuse_authorised"])
            self.assertFalse(result["execution_authorised"])
            self.assertFalse(retain_candidate(ledger,**args)["observation_added"])
