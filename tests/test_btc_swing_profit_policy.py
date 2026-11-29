import unittest

from trading.btc_swing_profit_policy import bucket, decision_advantages, payoff_breakdown
from trading.btc_swing_single_position import HOLD, HOUR, LAG


class SwingProfitPolicyTests(unittest.TestCase):
    def test_positive_trade_can_be_worse_than_waiting_for_a_larger_trade(self):
        rows = [{"at": 0, "net_usd": 3}, {"at": HOUR, "net_usd": 8},
                {"at": HOLD + LAG + HOUR, "net_usd": 2}]
        self.assertEqual(decision_advantages(rows), [-5, 8, 2])

    def test_reentry_is_allowed_at_the_exit_boundary(self):
        rows = [{"at": 0, "net_usd": 1}, {"at": HOLD + LAG, "net_usd": 3}]
        self.assertEqual(decision_advantages(rows), [1, 3])

    def test_payoff_weights_magnitudes_as_well_as_win_probability(self):
        self.assertEqual([bucket(n) for n in (-300, 0, 300, 301)], [0, 1, 2, 3])
        model = {"center": [0], "scale": [1], "trees": [],
                 "classes": [0, 1, 2, 3], "mean_bps_by_class": {"0": -400, "1": -200, "2": 100, "3": 700},
                 "layers": [{"weights": [[0], [0], [0], [0]], "bias": [0, 0, 0, 0]}]}
        result = payoff_breakdown(model, [1])
        self.assertEqual(result["win_probability"], 0.5)
        self.assertEqual(result["gain_if_win_bps"], 400)
        self.assertEqual(result["loss_if_not_win_bps"], 300)
        self.assertEqual(result["expected_net_bps"], 50)
