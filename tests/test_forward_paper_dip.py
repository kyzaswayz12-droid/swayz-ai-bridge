from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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

            with connect(ledger) as db:
                self.assertEqual(tick(db,directory,START-1,never,missing)["state"], "armed")
                self.assertEqual(tick(db,directory,START+35,never,missing)["state"], "warming_up")
                self.assertEqual(tick(db,directory,FIRST_SIGNAL+35,lambda _: (True,{}),missing)["positions"],
                                 {"pending": 2})
                self.assertEqual(tick(db,directory,entry+35,never,quotes)["positions"], {"open": 2})
                self.assertEqual(tick(db,directory,entry+60,never,quotes)["positions"], {"open": 2})
            with connect(ledger) as db:
                self.assertEqual(tick(db,directory,exit_+35,never,missing)["positions"], {"open": 2})
                self.assertEqual(tick(db,directory,exit_+BOOK_DEADLINE,never,missing)["positions"], {"open": 2})
                done = tick(db,directory,exit_+HOUR+35,never,quotes)
                self.assertEqual(done["completed_round_trips"], 2)
                self.assertEqual(done["late_exits"], 2)
                self.assertEqual(done["venue_net_usd"]["coinbase"], "0.797999")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 6)
