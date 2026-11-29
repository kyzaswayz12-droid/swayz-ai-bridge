from datetime import date
import io
import unittest

from trading.depth_replay import D, eligibility, replay_day, sample_books, sweep


class DepthReplayTests(unittest.TestCase):
    def test_incremental_updates_are_causal_and_snapshot_replaces_book(self):
        rows = io.StringIO(
            "exchange,symbol,timestamp,local_timestamp,is_snapshot,side,price,amount\n"
            "kraken,XBT/USD,10,10,false,bid,999,5\n"
            "kraken,XBT/USD,20,20,true,bid,99,1\n"
            "kraken,XBT/USD,20,20,true,ask,101,2\n"
            "kraken,XBT/USD,30,30,false,ask,102,3\n"
            "kraken,XBT/USD,40,40,false,ask,101,0\n"
            "kraken,XBT/USD,50,50,true,bid,98,1\n"
            "kraken,XBT/USD,50,50,true,ask,100,2\n"
            "kraken,XBT/USD,60,60,false,ask,103,1\n"
        )
        sampled = sample_books(rows, "kraken", [10, 20, 30, 39, 40, 50, 60])
        self.assertIsNone(sampled[10])
        self.assertIsNone(sampled[20])
        self.assertEqual(sampled[30].asks, ((D(101), D(2)), (D(102), D(3))))
        self.assertEqual(sampled[39], sampled[30])
        self.assertEqual(sampled[40].asks, ((D(102), D(3)),))
        self.assertIsNone(sampled[50])
        self.assertEqual(sampled[60].asks, ((D(100), D(2)), (D(103), D(1))))

    def test_sweep_costs_use_only_displayed_levels(self):
        levels = ((D(100), D("0.02")), (D(101), D("0.03")))
        self.assertEqual(sweep(levels, D("0.04")), (D("0.04"), D("4.02"), 2))
        self.assertEqual(sweep(levels, D("0.10")), (D("0.05"), D("5.03"), 2))
        self.assertEqual(eligibility(None, None, 0), "missing_book")

    def test_reserved_day_is_rejected_before_reading_archives(self):
        with self.assertRaisesRegex(ValueError, "reserved"):
            next(replay_day(date(2026, 9, 1), {}, 10))
