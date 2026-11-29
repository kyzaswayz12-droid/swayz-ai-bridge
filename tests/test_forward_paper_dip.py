from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.btc_forward_execution_audit import audit
from trading.depth_replay import Depth, VENUES
from trading.execution_checks import SECOND_US
from trading.forward_paper_dip import (
    BOOK_DEADLINE, FIRST_SIGNAL, HOLD, HOUR, START, connect, hourly_signal, tick,
)


class ForwardPaperDipTests(unittest.TestCase):
    def test_signal_uses_only_closed_hourly_buckets_and_strict_signs(self):
        def fetch(url, **kwargs):
            return [[at, 0, 0, 0, 110 if at == START-HOUR else
                     120 if at == START-25*HOUR else 100]
                    for at in range(START-169*HOUR, START+HOUR, HOUR)]

        accepted, data = hourly_signal(START, fetch)
        self.assertTrue(accepted)
        self.assertEqual(data["close"], "110")
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            hourly_signal(START, lambda url, **kwargs: fetch(url, **kwargs)[1:])

    def test_invalid_closed_candles_skip_and_log_once(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            with closing(connect(path / "trial.sqlite")) as db:
                def gap(_):
                    raise ValueError("Incomplete Coinbase hourly lookback")
                no_books = lambda *args, **kwargs: ({}, {})
                tick(db, path, FIRST_SIGNAL + 35, gap, no_books)
                tick(db, path, FIRST_SIGNAL + 95, lambda _: (True, {}), no_books)
                self.assertEqual(db.execute("SELECT state FROM decisions").fetchone()[0], "data_gap")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 0)

    def test_two_venue_trial_records_entry_late_exit_and_survives_restart(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            ledger = directory/"trial.sqlite"
            never = lambda _: (False, {})
            missing = lambda *a, **k: ({}, {})
            entry = FIRST_SIGNAL + HOUR
            exit_ = entry + HOLD

            def quotes(directory, probes, minutes, *, depth):
                self.assertEqual(depth, 10)
                books = {}
                for venue in VENUES:
                    books[venue] = {}
                    for at in probes:
                        slot = at // SECOND_US // HOUR * HOUR
                        price = D(100000 if slot == entry else 101000)
                        books[venue][at] = Depth(at, ((price, D("0.01")),), ((price+1, D("0.01")),))
                return books, {}

            with closing(connect(ledger)) as db:
                self.assertEqual(tick(db,directory,START-1,never,missing)["state"], "armed")
                self.assertEqual(tick(db,directory,START+35,never,missing)["state"], "warming_up")
                self.assertEqual(tick(db,directory,FIRST_SIGNAL+35,lambda _: (True,{}),missing)["positions"],
                                 {"pending": 2})
                self.assertEqual(tick(db,directory,entry+35,never,quotes)["positions"], {"open": 2})
                self.assertEqual(tick(db,directory,entry+60,never,quotes)["positions"], {"open": 2})
            with closing(connect(ledger)) as db:
                resumed = exit_ + 3 * HOUR
                self.assertEqual(tick(db,directory,resumed+35,lambda _: (True, {}),missing)["positions"],
                                 {"open": 2})
                self.assertEqual(db.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM decisions WHERE state='missed_observation'").fetchone()[0], 74)
                done = tick(db,directory,resumed+95,never,quotes)
                self.assertEqual(done["completed_round_trips"], 2)
                self.assertEqual(done["late_exits"], 2)
                self.assertEqual(done["venue_net_usd"]["coinbase"], "0.797999")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 6)
                report = audit(db)
                self.assertEqual(len(report["round_trips"]), 2)
                for trade in report["round_trips"]:
                    self.assertTrue(trade["entry_lag_matches_manifest"])
                    self.assertEqual(trade["late_seconds"], 3 * HOUR)
                    self.assertLess(trade["uk_public_taker_scenario"]["net_usd"],
                                    trade["high_volume_tier_26bps_assumption"]["net_usd"])
                for venue in VENUES:
                    self.assertEqual(report["venues"][venue]["on_time_cost_scenarios"]["closed"], 0)
                    self.assertEqual(report["venues"][venue]["late_cost_scenarios"]["scored"], 1)
