import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone
from decimal import Decimal
from agent.correction_policy import CorrectionLedger
from agent.correction_eligibility import verify_eligibility,DOMAIN as ADJ_DOMAIN
from agent.authenticated_failure_record import collect_failure
from agent.correction_dispatch_rehearsal import rehearse,digest
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt,DOMAIN
from agent.corrective_provider_context import build_context
from agent.gbp_budget import GBPBudget
from agent.executor_terminal_evidence import sign_terminal
from agent.signed_handoff import sign_manifest_job
from agent.test_jobs import TestJob

def raw(d):
    return json.dumps(d,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")

class RehearsalTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix="swayz-rehearsal-")
        self.addCleanup(directory.cleanup)
        root=Path(directory.name)
        self.ledger=CorrectionLedger(root/"plans.db")
        self.addCleanup(self.ledger.close)
        path=str(root/"budget.db")
        self.budget=GBPBudget(path)
        self.addCleanup(self.budget.close)
        now=datetime.fromtimestamp(1002,timezone.utc)
        base="b"*40
        parent="slack-"+"d"*24
        child="slack-"+"a"*24
        provider="swayzprovider19700101s"+"d"*24
        key=b"k"*32
        independent=b"i"*32
        control=b"c"*32
        original={"description":"Test daily loss","receipt_sha256":"c"*64,
                  "stop_generation":1,"source_files":{"risk.py":"pass"},
                  "editable_files":["tests/test_risk.py"]}
        failed={"base_sha":base,"branch":"agent/failed",
                "changes":[{"path":"tests/test_risk.py","content":"peak = 2000"}]}
        failed["proposal_sha256"]=digest(failed)
        identity=dict(job_id=parent,manifest_sha256="e"*64,commit_sha=base,
                      image_digest="sha256:"+"1"*64,request_sha256="f"*64)
        excerpt="FAIL: threshold\nAssertionError: mismatch\nRan 2 tests in 0.01s\nFAILED (failures=1)"
        record=("failed",1,excerpt)
        envelope=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
            "docker_executed":True,"exit_code":1,"output_sha256":hashlib.sha256(excerpt.encode()).hexdigest()},key)
        ev=collect_failure(envelope,key,identity=identity,journal_record=record)
        adjudication=dict(job_id=parent,terminal_sha256=ev["terminal_sha256"],
            journal_sha256=ev["journal_sha256"],failed_proposal_sha256=failed["proposal_sha256"],
            original_context_sha256=digest(original),base_sha=base,provider_job=provider,
            category="test_assertion_failure",security_reviewed=True,reviewed_at=1001)
        predecessor=dict(envelope=envelope,executor_key=key,identity=identity,journal_record=record,
            adjudication=adjudication,signature=hmac.new(independent,ADJ_DOMAIN+raw(adjudication),hashlib.sha256).hexdigest(),
            adjudication_key=independent,predecessor_provider_job=provider)
        for name in ("openai","anthropic"):
            self.budget.reserve(provider+"-"+name,name,Decimal("0.02"),Decimal("0.8"),now)
            self.budget.settle(provider+"-"+name,Decimal("0.01"))
        eligibility=verify_eligibility(**predecessor,now=now,gbp_budget_db=path)
        request=prepare_correction_request(self.ledger,evidence=eligibility,child_job=child,
            base_sha=base,original_context=original,failed_proposal_sha256=failed["proposal_sha256"])
        receipt={"action":"approve_correction","child_job":child,
            "request_sha256":request["request_sha256"],"owner":"U123","channel":"C123",
            "event_ts":"1000.001","timestamp":1001,"nonce":"1"*32,"max_usd_cents":5}
        body=raw(receipt)
        accept_receipt(self.ledger,body,hmac.new(control,DOMAIN+body,hashlib.sha256).hexdigest(),
            key=control,owner="U123",channel="C123",now=1002)
        context=build_context(request,original,failed,receipt_sha256=hashlib.sha256(body).hexdigest(),
                              stop_generation=1)["context"]
        proposal={"base_sha":base,"branch":"agent/corrected",
                  "changes":[{"path":"tests/test_risk.py","content":"peak = 1000"}]}
        proposal["proposal_sha256"]=digest(proposal)
        baseline={"risk.py":b"pass"}
        expected={p:hashlib.sha256(v).hexdigest() for p,v in
                  {**baseline,"tests/test_risk.py":b"peak = 1000"}.items()}
        manifest={"provider_job":"swayzprovider19700101c"+"a"*24,
                  "proposal_sha256":proposal["proposal_sha256"],"development_context_sha256":digest(context),
                  "expected_hashes":expected,"patch_sha256":"f"*64}
        signed,sig=sign_manifest_job(TestJob(child,"kyzaswayz12-droid/swayz-ai-bridge",base,"python-unittest"),
                                     digest(manifest),key)
        execution={"job_id":child,"expected_commit_sha":base,"expected_manifest":digest(manifest),
                   "expected_hashes":expected,"scoped":True,"provider":"none","request_id":None,
                   "raw_hex":signed.hex(),"signature":sig,"image_digest":"sha256:"+"1"*64}
        child_identity=dict(job_id=child,manifest_sha256=digest(manifest),commit_sha=base,
                            image_digest=execution["image_digest"],request_sha256=digest(execution))
        out="Ran 2 tests in 0.01s\nOK"
        terminal=sign_terminal({**child_identity,"state":"passed","cleanup_verified":True,
            "docker_executed":True,"exit_code":0,"output_sha256":hashlib.sha256(out.encode()).hexdigest()},key)
        self.args=dict(fixture_root=root,child_job=child,key=control,owner="U123",channel="C123",now=now,
            original_context=original,failed_proposal=failed,stop_generation=1,gbp_budget_db=path,
            approved_fx=Decimal("0.8"),simulated_proposal=proposal,
            simulated_review={"proposal_sha256":proposal["proposal_sha256"],"approved":True,"findings":[]},
            terminal_envelope=terminal,executor_key=key,execution_identity=child_identity,
            journal_record=("passed",0,out),baseline=baseline,manifest=manifest,executor_request=execution,
            predecessor=predecessor)

    def test_complete_fixture_and_replay(self):
        result=rehearse(self.ledger,**self.args)
        self.assertEqual(result["state"],"passed")
        self.assertTrue(result["fixture_grant_claimed"])
        self.assertFalse(result["verified_fix"])
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(result["provider_calls"],0)
        with self.assertRaises(PermissionError):
            rehearse(self.ledger,**self.args)
        self.assertEqual(self.budget.db.execute("SELECT COUNT(*) FROM correction_budget_claims").fetchone()[0],1)

    def test_invalid_adjudication_does_not_reserve(self):
        with self.assertRaises(PermissionError):
            rehearse(self.ledger,**{**self.args,"predecessor":{**self.args["predecessor"],"signature":"0"*64}})
        self.assertEqual(self.budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],2)

    def test_review_rejection_cannot_report_pass(self):
        review={**self.args["simulated_review"],"approved":False,"findings":["incorrect fixture"]}
        result=rehearse(self.ledger,**{**self.args,"simulated_review":review})
        self.assertEqual(result["state"],"review_rejected")
        self.assertFalse(result["execution_authorised"])

    def test_tampered_executor_output_rejected(self):
        with self.assertRaises(PermissionError):
            rehearse(self.ledger,**{**self.args,"journal_record":("passed",0,"forged")})


    def test_failed_child_requires_paired_billing_before_second_plan(self):
        args=self.args
        excerpt="FAIL: threshold\nAssertionError: mismatch\nRan 2 tests in 0.01s\nFAILED (failures=1)"
        record=("failed",1,excerpt)
        identity=args["execution_identity"]
        key=args["executor_key"]
        terminal=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
            "docker_executed":True,"exit_code":1,
            "output_sha256":hashlib.sha256(excerpt.encode()).hexdigest()},key)
        result=rehearse(self.ledger,**{**args,"terminal_envelope":terminal,"journal_record":record})
        self.assertEqual(result["state"],"failed")
        child=args["child_job"]
        provider=args["manifest"]["provider_job"]
        ev=collect_failure(terminal,key,identity=identity,journal_record=record)
        independent=args["predecessor"]["adjudication_key"]
        adjudication=dict(job_id=child,terminal_sha256=ev["terminal_sha256"],
            journal_sha256=ev["journal_sha256"],
            failed_proposal_sha256=args["simulated_proposal"]["proposal_sha256"],
            original_context_sha256=digest(args["original_context"]),
            base_sha=identity["commit_sha"],provider_job=provider,
            category="test_assertion_failure",security_reviewed=True,reviewed_at=1001)
        check=dict(envelope=terminal,executor_key=key,identity=identity,journal_record=record,
            adjudication=adjudication,signature=hmac.new(independent,ADJ_DOMAIN+raw(adjudication),hashlib.sha256).hexdigest(),
            adjudication_key=independent,predecessor_provider_job=provider,
            now=args["now"],gbp_budget_db=args["gbp_budget_db"])
        with self.assertRaises(PermissionError):
            verify_eligibility(**check)
        receipt=self.ledger.db.execute("SELECT receipt_sha256 FROM correction_receipts WHERE child_job=?",(child,)).fetchone()[0]
        self.budget.reconcile_correction_pair(child_job=child,receipt_sha256=receipt,
            costs={"openai":Decimal("0"),"anthropic":Decimal("0")},evidence_sha256="9"*64)
        eligibility=verify_eligibility(**check)
        self.assertEqual(eligibility.evidence_sha256,ev["terminal_sha256"])
        second=prepare_correction_request(self.ledger,evidence=eligibility,child_job="slack-"+"2"*24,
            base_sha=identity["commit_sha"],original_context=args["original_context"],
            failed_proposal_sha256=args["simulated_proposal"]["proposal_sha256"])
        self.assertEqual(second["attempt"],2)
        self.assertEqual(second["root_job"],args["predecessor"]["identity"]["job_id"])
        self.assertFalse(second["execution_authorised"])
        with self.assertRaises(PermissionError):
            prepare_correction_request(self.ledger,evidence=eligibility,child_job="slack-"+"3"*24,
                base_sha=identity["commit_sha"],original_context=args["original_context"],
                failed_proposal_sha256=args["simulated_proposal"]["proposal_sha256"])
