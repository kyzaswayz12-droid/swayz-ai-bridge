import unittest

from trading.btc_swing_loss_feedback import diagnose_trade, market_context, policies_from_past
from trading.btc_swing_single_position import D


class SwingLossFeedbackTests(unittest.TestCase):
    def test_block_requires_enough_observed_losses_and_excludes_current_outcomes(self):
        context = market_context([0, -100, -200])
        history = [{"context": context, "closed_at": at, "net_usd": str(net),
                    "forecast_bps": 50, "actual_bps": net}
                   for at, net in enumerate((-5, -4, -3, 1, 2, 100))]
        self.assertFalse(policies_from_past(history, 4)[context]["block"])
        decision = policies_from_past(history, 5)[context]
        self.assertEqual(decision["completed"], 5)
        self.assertAlmostEqual(decision["losing_fraction"], 0.6)
        self.assertTrue(decision["block"])
        self.assertFalse(policies_from_past(history, 6)[context]["block"])

    def test_small_price_gain_can_be_lost_to_costs(self):
        trade = {"entry_utc": "2026-02-01T00:00:00+00:00", "exit_utc": "2026-02-04T00:00:00+00:00",
                 "pnl_usd": "-0.10"}
        prices = {1769904000: (D(100000),), 1770163200: (D(100100),)}
        result = diagnose_trade(prices, trade)
        self.assertEqual(result["outcome"], "costs_exceeded_price_gain")
        self.assertEqual(D(result["gross_usd"]), D("0.10"))
        self.assertEqual(D(result["cost_usd"]), D("0.20"))
