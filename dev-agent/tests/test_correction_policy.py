import tempfile
import unittest
from pathlib import Path
from dataclasses import replace

from agent.correction_policy import CorrectionLedger, TerminalEvidence, classify


def job(n):
    return "slack-" + format(n, "024x")


def evidence(n):
    return TerminalEvidence(job(n), "a"*64, "test_assertion_failure", True, True, True)


class CorrectionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"plans.sqlite"

    def test_three_attempts_persist_across_reopen(self):
        for n in range(1,4):
            ledger = CorrectionLedger(self.path)
            try:
                result = ledger.plan(evidence(n), job(n+1))
                self.assertEqual(result["root_job"], job(1))
                self.assertEqual(result["attempt"], n)
                self.assertEqual(result["reservation_usd"], "0.05")
                self.assertFalse(result["execution_authorised"])
                self.assertEqual(result["provider_calls"], 0)
                self.assertEqual(result["state"], "awaiting_fresh_approval")
            finally:
                ledger.close()
        ledger = CorrectionLedger(self.path)
        self.addCleanup(ledger.close)
        with self.assertRaisesRegex(PermissionError, "limit"):
            ledger.plan(evidence(4), job(5))

    def test_blocked_evidence_and_unknown_category(self):
        ledger = CorrectionLedger(self.path)
        self.addCleanup(ledger.close)
        for changes in ({"cleanup_verified":False}, {"security_verified":False},
                        {"budget_reconciled":False}, {"category":"provider_timeout"},
                        {"category":"unknown"}, {"security_verified":1}):
            bad = replace(evidence(1), **changes)
            self.assertNotEqual(classify(bad), "eligible_for_planning")
            with self.assertRaises(PermissionError):
                ledger.plan(bad,job(2))
        self.assertEqual(ledger.plan(evidence(1),job(2))["attempt"],1)

    def test_duplicate_and_cycle_rejected(self):
        ledger = CorrectionLedger(self.path)
        self.addCleanup(ledger.close)
        ledger.plan(evidence(1),job(2))
        for parent,child in ((1,3),(3,2),(2,1)):
            with self.assertRaises(PermissionError):
                ledger.plan(evidence(parent),job(child))
        with self.assertRaises(ValueError):
            ledger.plan(evidence(2),job(2))
        with self.assertRaises(ValueError):
            ledger.plan(replace(evidence(2), evidence_sha256="invalid"),job(3))
