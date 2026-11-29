from datetime import date, datetime
import unittest

from trading.btc_swing_cross_market_data import (
    FEATURES_BY_SOURCE, at_local, cash_session_open, features, timeline,
)


class SwingCrossMarketTests(unittest.TestCase):
    def test_release_is_joined_only_after_its_availability_time(self):
        days = [date(2025, 1, day) for day in range(2, 9)]
        raw = {name: [{"available_at": at_local(day, 17), "observed_date": day.isoformat(), "value": 100 + i}
                      for i, day in enumerate(days)] for name in FEATURES_BY_SOURCE}
        markets = timeline(raw)
        cutoff = at_local(days[-1], 17)
        before = features(markets, cutoff - 1)
        after = features(markets, cutoff)
        self.assertAlmostEqual(before["broad_dollar"][0], (105/104-1)*10_000)
        self.assertAlmostEqual(after["broad_dollar"][0], (106/105-1)*10_000)
        self.assertEqual(after["treasury_2y"][:2], (100, 500))

    def test_cash_session_handles_dst_holidays_and_early_closes(self):
        self.assertTrue(cash_session_open(at_local(date(2025, 7, 3), 12)))
        self.assertFalse(cash_session_open(at_local(date(2025, 7, 3), 13)))
        self.assertFalse(cash_session_open(at_local(date(2025, 7, 4), 12)))
        self.assertFalse(cash_session_open(at_local(date(2025, 1, 9), 12)))
        self.assertTrue(cash_session_open(int(datetime.fromisoformat("2026-03-09T13:30:00+00:00").timestamp())))
        self.assertFalse(cash_session_open(int(datetime.fromisoformat("2026-03-09T13:29:00+00:00").timestamp())))

    def test_timeline_rejects_reserved_release_times(self):
        raw = {name: [{"available_at": at_local(date(2026, 8, 31), 20),
                       "observed_date": "2026-08-31", "value": 5}] for name in FEATURES_BY_SOURCE}
        with self.assertRaisesRegex(ValueError, "reserved"):
            timeline(raw)
