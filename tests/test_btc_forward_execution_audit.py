from decimal import Decimal
import sqlite3
import unittest

from trading.btc_forward_execution_audit import audit, measure
from trading.forward_paper_dip import canonical, manifest


class ExecutionAuditTests(unittest.TestCase):
    def test_audit_rejects_a_different_frozen_manifest(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE trial (id INTEGER, rules TEXT)")
            db.execute("INSERT INTO trial VALUES (1,?)", (canonical({**manifest(), "size_btc": "1"}),))
            with self.assertRaisesRegex(ValueError, "frozen December"):
                audit(db)

    def test_same_spread_costs_both_sides(self):
        book = {"bids": [["99.98", "1"]], "asks": [["100.02", "1"]]}
        for side, price in (("buy", "100.02"), ("sell", "99.98")):
            evidence = {"quantity_btc": "0.001", "notional_usd": str(Decimal(price) / 1000),
                        "fee_usd": "0.0001", "books": {
                            phase: {"coinbase": book} for phase in ("submit", "arrival")}}
            with self.subTest(side=side):
                result = measure(side, evidence, "coinbase")
                self.assertEqual(result["spread_and_depth_bps"], 2)
                self.assertEqual(result["all_in_bps"], 12)
                self.assertEqual(result["extra_over_13_bps"], -1)
