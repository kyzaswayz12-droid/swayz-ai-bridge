import unittest

from trading.btc_hourly_model import FEATURES, fit
from trading.btc_hourly_payoff import expected_payoff, fit_payoff, score_policies


class HourlyPayoffTests(unittest.TestCase):
    def setUp(self):
        self.fit_rows = [
            {"status": "closed", "features": (indicator, *(0.0,) * (len(FEATURES) - 1)),
             "target": int(net > 0), "net_bps": net}
            for indicator, net in ((-1.0, -50.0), (1.0, 100.0)) for _ in range(5)
        ]
        self.probability = fit(self.fit_rows)

    def test_fit_uses_size_of_payoff_and_excludes_unresolved_exits(self):
        first = fit_payoff(self.fit_rows, self.probability)
        unresolved = {"status": "exit_unfilled", "features": (999.0,) * len(FEATURES), "net_bps": None}
        result = fit_payoff([*self.fit_rows, unresolved], self.probability)
        self.assertEqual(first, result)
        self.assertLess(expected_payoff(result, self.probability, self.fit_rows[0]["features"]), 0)
        self.assertGreater(expected_payoff(result, self.probability, self.fit_rows[-1]["features"]), 0)

    def test_incomplete_future_exit_does_not_remove_entry_signal(self):
        model = fit_payoff(self.fit_rows, self.probability)
        sample = [{**self.fit_rows[-1], "status": "exit_unfilled", "net_bps": None,
                   "day": "2026-07-01", "venue": "coinbase", "momentum": True}]
        result = score_policies(sample, model, self.probability)["overall"]
        self.assertEqual(result["payoff"]["signals"], 1)
        self.assertEqual(result["payoff"]["unresolved_exit"], 1)
        self.assertIsNone(result["payoff"]["mean_completed_net_bps"])
