import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.btc_swing_context_data import derivatives_features, macro_features, macro_timeline, read_hourly_liquidity


class SwingContextDataTests(unittest.TestCase):
    def test_only_published_macro_is_visible(self):
        rows = [
            {"kind": "cpi", "available_at_utc": "1970-01-01T01:00:00+00:00", "actual": 0.2},
            {"kind": "fomc", "available_at_utc": "1970-01-01T02:00:00+00:00"},
            {"kind": "cpi", "available_at_utc": "1970-01-01T03:00:00+00:00", "actual": 0.5},
        ]
        timeline = macro_timeline(rows)
        self.assertIsNone(macro_features(7199, timeline))
        self.assertEqual(macro_features(10799, timeline)[0], 0.2)
        self.assertEqual(macro_features(10800, timeline)[0], 0.5)

    def test_derivatives_use_old_funding_and_lagged_premium(self):
        x = derivatives_features(14400, [7200, 14400], {7200: 1, 14400: 99}, {10800: 2, 14400: 99})
        self.assertEqual(x[:2], (1, 2))

    def test_cross_venue_snapshot_never_uses_future_or_stale_quotes(self):
        rows = [("coinbase", 3600, 3599), ("kraken", 3601, 3601),
                ("coinbase", 7200, 7199), ("kraken", 7200, 7184),
                ("coinbase", 10800, 10799), ("kraken", 10800, 10798)]
        with TemporaryDirectory() as directory:
            source = Path(directory) / "quotes.csv"
            with source.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("venue","available_at_us","source_received_at_us","bid","ask",
                                 "bid_size_btc","ask_size_btc"))
                writer.writerows((venue, received * 10**6, observed * 10**6, 100, 101, 1, 2)
                                 for venue, received, observed in rows)
            result = read_hourly_liquidity([source])
        self.assertEqual(set(result), {10800})
