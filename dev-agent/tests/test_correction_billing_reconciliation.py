import copy
import hashlib
import hmac
import json
import tempfile
import unittest
from datetime import datetime,timezone
from decimal import Decimal
from pathlib import Path
from agent.gbp_budget import GBPBudget
from deployment.swayz_reconcile_correction import verify_billing,DOMAIN

class CorrectionBillingTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.budget=GBPBudget(str(Path(folder.name)/"budget.sqlite3"))
        self.addCleanup(self.budget.close)
        self.now=datetime(2026,12,7,tzinfo=timezone.utc)
        self.child="slack-"+"a"*24
        self.provider="swayzprovider20261207c"+"a"*24
        self.receipt="b"*64
        self.key=b"billing-only-test-key".ljust(32,b"x")
        self.args=dict(provider_job=self.provider,child_job=self.child,
            request_sha256="c"*64,receipt_sha256=self.receipt,context_sha256="d"*64,
            openai_usd=Decimal("0.02"),claude_usd=Decimal("0.03"),
            gbp_per_usd=Decimal("0.8"),now=self.now)
        self.budget.reserve_correction_pair(**self.args)
        self.attestation={"child_job":self.child,"provider_job":self.provider,
            "receipt_sha256":self.receipt,"reviewed_at":int(self.now.timestamp()),
            "final_billing_confirmed":True,"charges":{
                p:{"request_id":self.provider+"-"+p,"actual_gbp":"0.01",
                   "source_sha256":("e" if p=="openai" else "f")*64}
                for p in ("openai","anthropic")}}

    def signed(self,a):
        raw=json.dumps(a,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
        return {"attestation":a,"signature":hmac.new(self.key,DOMAIN+raw,hashlib.sha256).hexdigest()}

    def settle(self,a):
        d,costs,digest=verify_billing(self.signed(a),self.key,self.child,self.now)
        return self.budget.reconcile_correction_pair(child_job=self.child,
            receipt_sha256=d["receipt_sha256"],costs=costs,evidence_sha256=digest)

    def states(self):
        return self.budget.db.execute("SELECT status,actual_gbp FROM gbp_reservations ORDER BY provider").fetchall()

    def test_signed_pair_settles_and_claim_stays_consumed(self):
        result=self.settle(self.attestation)
        self.assertEqual(result["state"],"paired_billing_reconciled")
        self.assertFalse(result["claim_reusable"])
        self.assertEqual(self.states(),[("settled","0.01")]*2)
        self.assertEqual(self.settle(self.attestation),result)
        with self.assertRaises(PermissionError):
            self.budget.reserve_correction_pair(**self.args)

    def test_overrun_second_provider_rolls_back_first(self):
        a=copy.deepcopy(self.attestation)
        a["charges"]["anthropic"]["actual_gbp"]="0.025"
        with self.assertRaises(PermissionError):
            self.settle(a)
        self.assertEqual(self.states(),[("reserved",None)]*2)

    def test_unsigned_and_nonfinal_evidence_keeps_holds(self):
        d=self.signed(copy.deepcopy(self.attestation))
        d["attestation"]["charges"]["openai"]["actual_gbp"]="0"
        with self.assertRaises(PermissionError):
            verify_billing(d,self.key,self.child,self.now)
        a=copy.deepcopy(self.attestation)
        a["final_billing_confirmed"]=False
        with self.assertRaises(PermissionError):
            self.settle(a)
        self.assertEqual(self.states(),[("reserved",None)]*2)

    def test_stale_wrong_receipt_and_missing_charge(self):
        for changes in ({"reviewed_at":int(self.now.timestamp())-901},
                        {"receipt_sha256":"0"*64},{"charges":{}}):
            with self.subTest(changes=changes):
                with self.assertRaises((PermissionError,ValueError)):
                    self.settle({**self.attestation,**changes})
        self.assertEqual(self.states(),[("reserved",None)]*2)

    def test_conflicting_reconciliation_cannot_change_costs(self):
        self.settle(self.attestation)
        a=copy.deepcopy(self.attestation)
        a["charges"]["openai"]["actual_gbp"]="0"
        with self.assertRaises(PermissionError):
            self.settle(a)
        self.assertEqual(self.states(),[("settled","0.01")]*2)

    def test_interrupted_partial_settlement_remains_manual(self):
        self.budget.settle(self.provider+"-openai",Decimal("0.01"))
        with self.assertRaises(PermissionError):
            self.settle(self.attestation)
        self.assertEqual(self.states(),[("reserved",None),("settled","0.01")])
