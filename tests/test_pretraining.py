from datetime import date, datetime, timezone
from decimal import Decimal as D
import unittest

from trading.economic_events import CpiRelease
from trading.execution_checks import Book, BookHistory, ExecutionPolicy, paper_fill
from trading.market_context import CpiExpectation, ContextTimeline, cpi_surprise
from trading.pretraining import data_split, development_features, grouped_calibration


def book(at, bid="99.99", ask="100", size="2", received=None):
    return Book(at, at if received is None else received, D(bid), D(ask), D(size), D(size))


class PretrainingTests(unittest.TestCase):
    def test_latency_uses_only_available_quote_and_caps_the_fill_at_displayed_size(self):
        primary = BookHistory([book(0), book(200_000, "100", "100.01", "0.5"), book(300_000, "105", "105.01")])
        peer = BookHistory([book(0), book(200_000, "100", "100.01"), book(300_000, "105", "105.01")])
        result = paper_fill(primary, peer, at_us=0, side="buy", quantity=D("1"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["price"], D("100.01"))
        self.assertEqual(result["filled_quantity"], D("0.5"))
        self.assertEqual(result["cancelled_quantity"], D("0.5"))
        self.assertEqual(result["fee_usd"], D("0.050005"))
        self.assertEqual(result["signed_delay_cost_bps"], D("1"))

    def test_stress_cases_defer_for_stale_wide_disagreeing_or_empty_books(self):
        policy = ExecutionPolicy(latency_us=0)
        good = BookHistory([book(0)])
        cases = [
            (BookHistory([book(0, received=-3_000_000)]), good, "stale_decision_quote"),
            (BookHistory([book(0, "98", "101")]), good, "wide_spread"),
            (good, BookHistory([book(0, "101", "101.01")]), "feeds_disagree"),
            (BookHistory([book(0, size="0")]), good, "no_displayed_liquidity"),
            (good, BookHistory([]), "missing_decision_reference_quote"),
        ]
        for primary, reference, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(paper_fill(primary, reference, at_us=0, side="buy",
                                            quantity=D("1"), policy=policy),
                                 {"status": "sit_out", "reason": reason})

    def test_surprise_requires_a_pre_release_expectation_and_respects_as_of(self):
        release_at = datetime.fromisoformat("2026-07-14T12:30:00+00:00")
        release = CpiRelease("source", "ID", "2026-06", release_at, D("-0.4"), D("3.5"))
        early = CpiExpectation("2026-06", datetime.fromisoformat("2026-07-13T23:00:00+00:00"), D("-0.1"), "source")
        late = CpiExpectation("2026-06", release_at, D("-0.4"), "source")
        self.assertIsNone(cpi_surprise(release, [early], early.available_at))
        result = cpi_surprise(release, [early, late], release_at)
        self.assertEqual(result["surprise_percentage_points"], D("-0.3"))

    def test_local_overlap_and_regime_features_only_appear_after_sufficient_history(self):
        start = int(datetime.fromisoformat("2026-08-01T13:00:00+00:00").timestamp() // 60)
        ctx = ContextTimeline([
            {"kind": "policy_news", "source_url": "https://source.example/news",
             "available_at_utc": "2026-08-01T13:17:00+00:00"},
        ])
        quotes = {("kraken", start + i): (0, 100 + i / 10, 0.1) for i in range(17)}
        output = list(development_features(quotes, {("kraken", start + 15): D(4)},
                                           {("kraken", date(2026, 8, 1))}, ctx))
        self.assertEqual(len(output), 2)
        self.assertEqual(output[0]["split"], "validation")
        self.assertEqual(output[0]["direction"], "rising")
        self.assertEqual(output[0]["traded_btc_last_minute"], D(4))
        self.assertEqual(output[0]["regional_hour_overlap"], "london+new_york")
        self.assertIsNone(output[0]["policy_news_source"])
        self.assertIsNotNone(output[1]["policy_news_source"])
        self.assertEqual(data_split(date(2026, 6, 30)), "fit")
        self.assertEqual(data_split(date(2026, 7, 1)), "validation")
        self.assertEqual(data_split(date(2026, 9, 1)), "final_test")

    def test_overconfidence_and_fit_only_baseline_are_reported(self):
        record = {"score": 0.9, "accepted": False, "venue": "kraken", "direction": "falling",
                  "volatility": "volatile", "utc_day_type": "weekday", "regional_hour_overlap": "london"}
        result = grouped_calibration([True, False], [record])
        self.assertEqual(result["overall"]["confident_false_accepts"], 1)
        self.assertEqual(result["overall"]["fit_rate_brier_score"], 0.25)
        self.assertAlmostEqual(result["volatility=volatile"]["brier_score"], 0.81)
