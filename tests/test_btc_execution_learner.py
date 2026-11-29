import io
import unittest
from datetime import datetime

from trading.btc_execution_learner import DECISION_OFFSET, examples, order_features
from trading.execution_checks import Book, BookHistory, D


class BtcExecutionLearnerTests(unittest.TestCase):
    def test_arrival_changes_label_without_changing_features_or_quote_rule(self):
        row = {
            "available_at_utc": "2026-07-01T00:16:00+00:00", "split": "validation", "venue": "coinbase",
            "return_15m_bps": "1", "realized_volatility_15m_bps": "3", "traded_btc_last_minute": "1",
            "utc_day_type": "weekday", "direction": "sideways", "volatility": "calm",
            "regional_hour_overlap": "tokyo",
            "london_local_time": "2026-07-01T01:16:00+01:00",
            "new_york_local_time": "2026-06-30T20:16:00-04:00",
            "tokyo_local_time": "2026-07-01T09:16:00+09:00",
        }
        minute = int(datetime.fromisoformat(row["available_at_utc"]).timestamp()) * 1_000_000
        early = Book(minute, minute - 10_000, D("99999"), D("100000"), D("1"), D("1"))
        late = Book(minute + 1_000_000, minute + 999_000, early.bid, early.ask, D("0.0001"), D("0.0001"))
        quotes = {("validation", "coinbase"): BookHistory([early, late]),
                  ("validation", "kraken"): BookHistory([early])}
        stream = io.StringIO(",".join(row) + "\n" + ",".join(row.values()) + "\n")
        _, example = next(examples(stream, quotes))
        self.assertFalse(example["accepted"])
        self.assertTrue(example["rule_accepts"])
        at = minute + DECISION_OFFSET
        self.assertIn(example["features"],
                      [order_features(row, early, early, at, side, D("0.001")) for side in ("buy", "sell")])

    def test_final_period_is_rejected_before_loading_a_quote(self):
        feature = io.StringIO("available_at_utc,split,venue\n2026-09-01T00:16:00+00:00,validation,coinbase\n")
        with self.assertRaisesRegex(ValueError, "Final-test"):
            next(examples(feature, {}))
