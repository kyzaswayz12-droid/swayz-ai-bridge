import io
import unittest

from trading.btc_hourly_model import decision_features, policy_summary, read_development


class HourlyModelTests(unittest.TestCase):
    def test_trade_outcome_cannot_change_decision_features(self):
        row = {"return_15m_bps": "15", "realized_volatility_15m_bps": "8", "spread_bps": "0.1",
               "traded_btc_last_minute": "1.25", "utc_day_type": "weekend", "venue": "coinbase"}
        self.assertEqual(decision_features({**row, "net_return_bps": "200", "covers_costs": "1"}),
                         decision_features({**row, "net_return_bps": "-200", "covers_costs": "0"}))

    def test_unresolved_exits_are_reported_without_fabricated_returns(self):
        rows = [{"status": "closed", "net_bps": 25}, {"status": "exit_unfilled", "net_bps": None}]
        result = policy_summary(rows, lambda _: True)
        self.assertEqual(result["mean_completed_net_bps"], 25)
        self.assertEqual(result["unresolved_exit"], 1)
        self.assertEqual(result["signals"], 2)

    def test_fit_and_validation_input_refuses_final_test_dates(self):
        rows = io.StringIO("available_at_utc,split,venue\n2026-09-01T01:00:00+00:00,validation,coinbase\n")
        with self.assertRaisesRegex(ValueError, "reserved"):
            read_development(rows)
