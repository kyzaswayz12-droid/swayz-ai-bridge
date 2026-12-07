import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from agent.correction_policy import CorrectionLedger, TerminalEvidence
from agent.structured_correction_request import prepare_correction_request
from agent.signed_correction_approval import accept_receipt, DOMAIN
from agent.gbp_budget import GBPBudget
from agent.correction_budget_preflight import preflight


class CorrectionBudgetPreflightTests(unittest.TestCase):
    def test_shared_budget_and_receipt_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            ledger=CorrectionLedger(root/"correction.db")
            self.addCleanup(ledger.close)
            budget=GBPBudget(str(root/"budget.db"))
            self.addCleanup(budget.close)
            child="slack-"+"a"*24
            context={"description":"Test risk","receipt_sha256":"e"*64,
                     "stop_generation":1,"source_files":{"risk.py":"pass"},
                     "editable_files":["tests/test_risk.py"]}
            request=prepare_correction_request(ledger,
                evidence=TerminalEvidence("slack-"+"b"*24,"c"*64,
                    "test_assertion_failure",True,True,True),
                child_job=child,base_sha="d"*40,original_context=context,
                failed_proposal_sha256="f"*64)
            key=b"k"*32
            receipt={"action":"approve_correction","child_job":child,
                "request_sha256":request["request_sha256"],"owner":"U123",
                "channel":"C123","event_ts":"1000.001","timestamp":1001,
                "nonce":"1"*32,"max_usd_cents":5}
            raw=json.dumps(receipt,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
            accept_receipt(ledger,raw,hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),
                key=key,owner="U123",channel="C123",now=1002)
            now=datetime.fromtimestamp(1002,timezone.utc)
            args=dict(child_job=child,key=key,owner="U123",channel="C123",now=now,
                original_context=context,gbp_budget_db=str(root/"budget.db"),
                approved_fx=Decimal("0.8"))
            result=preflight(ledger,**args)
            self.assertFalse(result["execution_authorised"])
            self.assertFalse(result["reservation_created"])
            self.assertEqual(result["provider_calls"],0)
            self.assertLessEqual(Decimal(result["estimated_reservation_usd"]),Decimal("0.05"))
            self.assertEqual(budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],0)
            for change in ({"owner":"U999"},{"key":b"x"*32},
                {"now":datetime.fromtimestamp(1100,timezone.utc)},
                {"original_context":{**context,"description":"Different task"}}):
                with self.assertRaises(PermissionError):
                    preflight(ledger,**{**args,**change})
            budget.reserve("other","openai",Decimal("5"),Decimal("1"),now)
            with self.assertRaisesRegex(PermissionError,"budget exhausted"):
                preflight(ledger,**args)
            budget.settle("other",Decimal("0"))
            budget.reserve("swayzprovider19700101c"+child[6:]+"-openai","openai",Decimal("0.01"),Decimal("1"),now)
            with self.assertRaisesRegex(PermissionError,"already reserved"):
                preflight(ledger,**args)
            self.assertEqual(budget.db.execute("SELECT COUNT(*) FROM gbp_reservations").fetchone()[0],2)
