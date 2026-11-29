import io
import unittest

from trading.btc_fill_fraction import fill_detail, outcomes
from trading.execution_checks import Book, D
from trading.market_learner import AdmissionNetwork


class BtcFillFractionTests(unittest.TestCase):
    def test_fractional_target_can_train_the_network(self):
        network = AdmissionNetwork(feature_count=1)
        features = (0.0,)
        network.train([(features, 0.65)], epochs=1000)
        self.assertAlmostEqual(network.forward(features)[2], 0.65, places=2)

    def test_partial_fill_preserves_price_fee_and_unfilled_reason(self):
        book = Book(0, 0, D("99"), D("101"), D(1), D(1))
        row = fill_detail({"status": "partial", "filled_quantity": D("0.002"),
                           "price": D("101"), "fee_usd": D("0.000202")}, D("0.005"), book, "buy")
        self.assertEqual(row["fill_fraction"], 0.4)
        self.assertEqual(row["unfilled_btc"], "0.003")
        self.assertEqual(row["fee_usd"], "0.000202")
        self.assertEqual(row["cost_bps"], 110.1)
        self.assertEqual(row["unfilled_reason"], "insufficient_displayed_size")

    def test_sit_out_has_zero_fill_and_no_execution_price(self):
        row = fill_detail({"status": "sit_out", "reason": "wide_spread"}, D("0.001"), None, "sell")
        self.assertEqual(row["fill_fraction"], 0.0)
        self.assertEqual(row["unfilled_reason"], "wide_spread")
        self.assertIsNone(row["price_usd"])
        self.assertIsNone(row["cost_bps"])

    def test_reserved_period_is_rejected_before_quote_lookup(self):
        rows = io.StringIO("available_at_utc,venue,split\n2026-09-01T01:00:00+00:00,kraken,validation\n")
        with self.assertRaisesRegex(ValueError, "reserved"):
            next(outcomes(rows, {}))
