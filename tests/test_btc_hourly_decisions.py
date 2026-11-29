import io
import unittest

from trading.btc_hourly_decisions import HOUR_SECONDS, SECOND, benchmark, label_rows, opportunity
from trading.execution_checks import Book, BookHistory, D


class HourlyDecisionTests(unittest.TestCase):
    def history(self, exit_bid):
        exit_at = HOUR_SECONDS * SECOND
        return BookHistory([Book(0, 0, D("99999"), D("100000"), D("1"), D("1")),
                            Book(exit_at, exit_at, D(exit_bid), D(exit_bid) + 1, D("1"), D("1"))])

    def test_target_accounts_for_both_fee_legs(self):
        for exit_bid, profitable in (("100100", 0), ("100300", 1)):
            with self.subTest(exit_bid=exit_bid):
                history = self.history(exit_bid)
                result = opportunity(history, history, 0)
                self.assertEqual(result["status"], "closed")
                self.assertEqual(result["covers_costs"], profitable)

    def test_unobserved_exit_has_no_profit_label(self):
        history = BookHistory(self.history("100300").books[:1])
        result = opportunity(history, history, 0)
        self.assertEqual(result["status"], "exit_unfilled")
        self.assertNotIn("covers_costs", result)
        result["momentum_enters"] = 1
        outcome = benchmark([result])["momentum"]
        self.assertEqual(outcome["unresolved_exits"], 1)
        self.assertIsNone(outcome["mean_closed_net_bps"])

    def test_holdout_is_rejected_before_reading_any_labels(self):
        features = io.StringIO("available_at_utc,split,venue\n2026-09-01T00:16:00+00:00,validation,kraken\n")
        with self.assertRaisesRegex(ValueError, "reserved"):
            next(label_rows(features, {}))
