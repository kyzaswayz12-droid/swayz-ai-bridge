import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.btc_swing_market_structure import (
    Bar, HOUR, LOOKBACK, candle_features, neckline_break, read_book_changes, shape,
)


class SwingMarketStructureTests(unittest.TestCase):
    def test_candle_shape_uses_last_closed_bar_and_counts_both_wicks(self):
        decision = LOOKBACK * HOUR
        bars = {at: Bar(100, 110, 90, 100) for at in range(0, decision, HOUR)}
        bars[decision - HOUR] = Bar(100, 110, 90, 105)
        bars[decision] = Bar(105, 300, 5, 250)
        geometry, flags = candle_features(bars, decision)
        self.assertEqual(geometry, (0.25, 0.25, 0.5, 2000, 0.75))
        self.assertEqual(flags[0], 0)
        self.assertEqual(shape(Bar(100, 100, 100, 100)), (0, 0, 0, 0, 0.5))

    def test_head_and_shoulders_requires_confirmed_peaks_and_neckline_cross(self):
        bars = [Bar(100, 101, 99, 100) for _ in range(24)]
        for at, high in [(5, 105), (12, 110), (19, 105)]:
            bars[at] = Bar(100, high, 99, 100)
        for at in (8, 16):
            bars[at] = Bar(100, 101, 96, 100)
        bars[-1] = Bar(100, 101, 94, 95)
        self.assertFalse(neckline_break(bars[:22]))
        self.assertFalse(neckline_break(bars[:-1]))
        self.assertTrue(neckline_break(bars))
        inverse = [Bar(220-b.opening, 220-b.low, 220-b.high, 220-b.close) for b in bars]
        self.assertTrue(neckline_break(inverse, inverse=True))

    def test_book_change_uses_paired_snapshots_available_before_each_cutoff(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.csv"
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("available_at_us", "source_received_at_us", "venue", "instrument",
                                 "bid", "ask", "bid_size_btc", "ask_size_btc"))
                for venue in ("coinbase", "kraken"):
                    for seconds, qty in ((3539, 1), (3599, 2), (3601, 99)):
                        writer.writerow((seconds*10**6, seconds*10**6, venue, "BTC/USD", 100, 101, qty, 1))
            snapshots = read_book_changes([path])
        self.assertEqual(set(snapshots), {3600})
        self.assertAlmostEqual(snapshots[3600][1], 1/3)
        self.assertAlmostEqual(snapshots[3600][3], 0.6931471805599453)
