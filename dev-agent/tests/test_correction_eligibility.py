import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
from agent.correction_eligibility import verify_eligibility,DOMAIN
from agent.executor_terminal_evidence import sign_terminal
from agent.authenticated_failure_record import collect_failure
from agent.gbp_budget import GBPBudget

class EligibilityTests(unittest.TestCase):
    def test_signed_adjudication_and_settled_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/"budget.db")
            budget=GBPBudget(path)
            self.addCleanup(budget.close)
            now=datetime.fromtimestamp(1002,timezone.utc)
            job="slack-"+"a"*24
            provider="swayzprovider19700101s"+"a"*24
            key=b"k"*32
            independent=b"i"*32
            identity=dict(job_id=job,manifest_sha256="b"*64,commit_sha="c"*40,
                          image_digest="sha256:"+"d"*64,request_sha256="e"*64)
            excerpt="FAIL: threshold\nAssertionError: mismatch\nRan 2 tests in 0.01s\nFAILED (failures=1)"
            record=("failed",1,excerpt)
            envelope=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
                    "docker_executed":True,"exit_code":1,
                    "output_sha256":hashlib.sha256(excerpt.encode()).hexdigest()},key)
            evidence=collect_failure(envelope,key,identity=identity,journal_record=record)
            adjudication=dict(job_id=job,terminal_sha256=evidence["terminal_sha256"],
                journal_sha256=evidence["journal_sha256"],failed_proposal_sha256="f"*64,
                original_context_sha256="1"*64,base_sha=identity["commit_sha"],provider_job=provider,
                category="test_assertion_failure",security_reviewed=True,reviewed_at=1001)
            signature=hmac.new(independent,DOMAIN+json.dumps(adjudication,sort_keys=True,
                separators=(",",":"),ensure_ascii=True).encode("ascii"),hashlib.sha256).hexdigest()
            args=dict(envelope=envelope,executor_key=key,identity=identity,journal_record=record,
                adjudication=adjudication,signature=signature,adjudication_key=independent,
                now=now,predecessor_provider_job=provider,gbp_budget_db=path)
            with self.assertRaises(PermissionError):
                verify_eligibility(**args)
            for name in ("openai","anthropic"):
                budget.reserve(provider+"-"+name,name,Decimal("0.02"),Decimal("0.8"),now)
            with self.assertRaises(PermissionError):
                verify_eligibility(**args)
            for name in ("openai","anthropic"):
                budget.settle(provider+"-"+name,Decimal("0.01"))
            self.assertTrue(verify_eligibility(**args).budget_reconciled)
            for changes in ({"signature":"0"*64},{"adjudication_key":key},
                            {"journal_record":("failed",1,excerpt+"x")},
                            {"now":datetime.fromtimestamp(2000,timezone.utc)}):
                with self.assertRaises(PermissionError):
                    verify_eligibility(**{**args,**changes})
