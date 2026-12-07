import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from agent.gbp_budget import GBPBudget
from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt, DOMAIN
from agent.correction_financial_admission import prepare_reservation, admit_production
from agent.development_provider_context import encode_development_context
from agent.collaboration_cost_preview import preview_task
from agent.split_provider_authority import OPENAI_OUTPUT_TOKENS


class FinancialAdmissionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"budget.db"
        self.budget=GBPBudget(str(self.path))
        self.addCleanup(self.budget.close)
        self.now=datetime.fromtimestamp(1002,timezone.utc)
        self.args=dict(provider_job="swayzprovider19700101c"+"a"*24,
             child_job="slack-"+"a"*24,request_sha256="b"*64,
             receipt_sha256="c"*64,context_sha256="d"*64,
             openai_usd=Decimal("0.02"),claude_usd=Decimal("0.03"),
             gbp_per_usd=Decimal("0.8"),now=self.now)

    def test_atomic_pair_and_consumption_survive_restart(self):
        result=self.budget.reserve_correction_pair(**self.args)
        self.assertEqual(result["state"],"reserved_no_grant")
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(result["provider_calls"],0)
        self.assertEqual(Decimal(result["reserved_gbp"]),Decimal("0.04"))
        other=GBPBudget(str(self.path))
        try:
            with self.assertRaises(PermissionError):
                other.reserve_correction_pair(**self.args)
            self.assertEqual(other.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],2)
            self.assertEqual(other.db.execute("SELECT COUNT(*) FROM correction_budget_claims").fetchone()[0],1)
        finally:
            other.close()

    def test_failure_of_second_insert_rolls_back_both_and_claim(self):
        self.budget.db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON gbp_reservations
             WHEN NEW.provider='anthropic' BEGIN SELECT RAISE(ABORT,'simulated fault'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.budget.reserve_correction_pair(**self.args)
        self.assertEqual(self.budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],0)
        self.assertIsNone(self.budget.db.execute("SELECT name FROM sqlite_master WHERE name='correction_budget_claims'").fetchone())

    def test_budget_and_duplicate_request_enforced(self):
        self.budget.reserve("ordinary","openai",Decimal("4.99"),Decimal("1"),self.now)
        with self.assertRaises(PermissionError):
            self.budget.reserve_correction_pair(**self.args)
        self.budget.settle("ordinary",Decimal("0"))
        with self.assertRaises(PermissionError):
            self.budget.reserve_correction_pair(**{**self.args,"openai_usd":Decimal("0.03")})
        self.budget.reserve(self.args["provider_job"]+"-anthropic","anthropic",
                            Decimal("0.01"),Decimal("1"),self.now)
        with self.assertRaises(PermissionError):
            self.budget.reserve_correction_pair(**self.args)
        self.assertEqual(self.budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],2)

    def test_prepare_prices_complete_correction_but_no_live_admission(self):
        ledger=CorrectionLedger(self.path.parent/"plans.db")
        self.addCleanup(ledger.close)
        context={"description":"Test daily loss","receipt_sha256":"e"*64,
                 "stop_generation":1,"source_files":{"risk.py":"pass"},
                 "editable_files":["tests/test_risk.py"]}
        failed={"base_sha":"f"*40,"branch":"agent/failed",
                "changes":[{"path":"tests/test_risk.py","content":"peak = 2000"}]}
        failed["proposal_sha256"]=hashlib.sha256(json.dumps(failed,sort_keys=True,
                separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()
        request=prepare_correction_request(ledger,
            evidence=TerminalEvidence("slack-"+"b"*24,"c"*64,
                "test_assertion_failure",True,True,True),
            child_job=self.args["child_job"],base_sha="f"*40,
            original_context=context,failed_proposal_sha256=failed["proposal_sha256"])
        key=b"k"*32
        receipt={"action":"approve_correction","child_job":request["child_job"],
                 "request_sha256":request["request_sha256"],"owner":"U123",
                 "channel":"C123","event_ts":"1000.001","timestamp":1001,
                 "nonce":"1"*32,"max_usd_cents":5}
        raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
        accept_receipt(ledger,raw,hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),
                       key=key,owner="U123",channel="C123",now=1002)
        result=prepare_reservation(ledger,child_job=request["child_job"],key=key,
            owner="U123",channel="C123",now=self.now,original_context=context,
            failed_proposal=failed,stop_generation=2,gbp_budget_db=str(self.path),
            approved_fx=Decimal("0.8"))
        quote=preview_task(encode_development_context(result["context"]),
                           openai_max_output_tokens=OPENAI_OUTPUT_TOKENS)
        self.assertEqual(result["openai_usd"],quote.openai_reservation_usd)
        self.assertEqual(result["claude_usd"],quote.claude_reservation_usd)
        self.assertEqual(result["provider_job"],self.args["provider_job"])
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(self.budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],0)
        with self.assertRaises(PermissionError):
            admit_production(result)
