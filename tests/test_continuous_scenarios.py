import csv
import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from trading.live_market_capture import BOOK_FIELDS, TRADE_FIELDS
from trading.scenarios import forward_ledger as ledger
from trading.scenarios.continuous import run
from trading.scenarios.forward_btc import DEFAULT_FEES
from trading.scenarios.forward_feeds import requirements

START = ledger.AFTER_HOLDOUT + 86400


class ForwardLoopTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.caps = self.root / "caps"
        self.caps.mkdir()
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.db = ledger.database(self.root / "test.sqlite3")
        self.addCleanup(self.db.close)
        self.tick(START)

    def tick(self, now, cmd="tick"):
        return run(
            self.db,
            cmd,
            self.caps,
            self.inbox,
            [0.001],
            DEFAULT_FEES,
            clock=lambda: now,
            detail=True,
        )

    def pair(self, venue, start, minutes):
        us = start * 1000000
        prefix = f"{venue}-{us}-{'a' * 32}-0"
        symbol = "BTC-USD" if venue == "coinbase" else "XBT-USD"
        with gzip.open(self.caps / (prefix + ".book.csv.gz"), "wt") as f:
            w = csv.writer(f)
            w.writerow(BOOK_FIELDS)
            for second in range(minutes * 60 + 1):
                stamp = us + second * 1000000
                for side, px in (("bid", 99999), ("ask", 100001)):
                    w.writerow(
                        [
                            venue,
                            symbol,
                            stamp,
                            stamp,
                            "true" if second == 0 else "false",
                            side,
                            px,
                            1,
                        ]
                    )
        with gzip.open(self.caps / (prefix + ".trades.csv.gz"), "wt") as f:
            w = csv.writer(f)
            w.writerow(TRADE_FIELDS)
            for sec in range(5, minutes * 60, 30):
                stamp = us + sec * 1000000
                w.writerow([venue, symbol, stamp, stamp, str(sec), 100000, "0.005"])

    def send(self, **r):
        data = json.dumps(r).encode()
        (self.inbox / (hashlib.sha256(data).hexdigest() + ".json")).write_bytes(data)

    def test_capture_to_decision_delayed_labels_and_retries(self):
        for v in DEFAULT_FEES:
            self.pair(v, START, 60)
            self.pair(v, START + 3600, 25)
        now = START + 600
        a = self.tick(now)
        self.assertEqual(a["state"], "BTC_observed")
        self.assertEqual(a["pending"], 2)
        self.db.close()
        self.db = ledger.database(self.root / "test.sqlite3")
        self.addCleanup(self.db.close)
        self.assertEqual(self.tick(now)["decisions"], 2)
        r = self.db.execute("SELECT * FROM decisions WHERE sid=0").fetchone()
        self.assertGreater(r["entry"], r["issued"])
        self.assertEqual(self.tick(r["due"] - 1)["outcomes"].get("complete"), 1)
        self.tick(r["due"] + 10)
        outcome = self.db.execute(
            "SELECT * FROM outcomes WHERE seq=?", (r["seq"],)
        ).fetchone()
        self.assertLess(outcome["policy"], -99)
        self.assertEqual(json.loads(outcome["detail"])["better_choice"], "comparator")
        self.assertEqual(outcome["control"], 0)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # Removing the captures leaves prior immutable decisions intact and expires new unpriced cases.
        for path in self.caps.iterdir():
            path.unlink()
        self.assertIn("awaiting", self.tick(now + 7 * 3600)["state"])
        self.assertGreater(self.tick(now + 8 * 3600)["outcomes"]["incomplete"], 0)

    def test_connector_joins_on_last_feed_and_prices_later(self):
        self.assertEqual(set(requirements()), set(range(1, 101)))
        event = "cpi-paper/1"

        def feed(topic, facts):
            self.send(
                kind="frame",
                event=event,
                topic=topic,
                source="fixture",
                known_at=START + 2,
                valid_until=START + 1000,
                facts=facts,
                features={"magnitude": 1.0},
                quality="complete",
            )

        self.send(
            kind="window",
            event=event,
            instrument="BTC/USD",
            venue="coinbase",
            unit="BTC",
            quantity=0.25,
            currency="USD",
            spec_version="cpi-v1",
            entry=START + 600,
            exit=START + 1200,
        )
        feed("us_cpi.first_release", {"s71.first_release_us_cpi_surprised": True})
        feed("us_cpi.prior_consensus", {})
        self.assertEqual(self.tick(START + 5)["decisions"], 0)
        feed("btc.depth", {"s71.price_confirmed_after_spread_settled": True})
        self.assertEqual(self.tick(START + 10)["scenarios"][71]["decisions"], 1)
        self.assertEqual(self.tick(START + 100)["decisions"], 1)
        self.send(
            kind="outcome",
            event=event + "#71",
            known_at=START + 1201,
            coverage="complete",
            source="paper ledger",
            policy={
                "gross_bps": 38,
                "execution_cost_bps": 20,
                "financing_paid_bps": -2,
            },
            comparator={
                "gross_bps": 0,
                "execution_cost_bps": 0,
                "financing_paid_bps": 0,
            },
        )
        result = self.tick(START + 1202)
        self.assertEqual(result["latest_lessons"][0]["regret_bps"], 20)
        self.assertEqual(result["latest_lessons"][0]["better_choice"], "policy")

    def test_prospective_clock_missing_feeds_and_invalid_records(self):
        fresh = ledger.database(":memory:")
        with fresh:
            pre = ledger.AFTER_HOLDOUT - 9000
            result = run(
                fresh, "tick", self.caps, self.inbox, [0.001], DEFAULT_FEES, lambda: pre
            )
            self.assertEqual(result["eligible_from"], ledger.AFTER_HOLDOUT)
            self.assertEqual(result["decisions"], 0)
        fresh.close()
        for key, quality, known in (
            ("stale", "incomplete", START + 2),
            ("future", "complete", START + 500),
        ):
            self.send(
                kind="frame",
                event=key,
                topic="btc.hourly",
                known_at=known,
                valid_until=START + 600,
                source="fixture",
                facts={"s1.registered_trigger": True},
                features={},
                quality=quality,
            )
            self.send(
                kind="window",
                event=key,
                entry=START + 400,
                exit=START + 800,
                instrument="BTC/USD",
                currency="USD",
                unit="BTC",
                quantity=10,
                venue="kraken",
                spec_version="1",
            )
        a = self.tick(START + 5)
        self.assertEqual(a["decisions"], 0)
        self.assertEqual(a["enrollments"]["skipped"], 1)
        self.assertEqual(a["connector_messages"]["rejected"], 1)

    def test_closed_qqq_bar_activates_cross_market_study(self):
        for v in DEFAULT_FEES:
            self.pair(v, START, 80)
        self.tick(START + 3600)
        close = START + 7200
        # Use both real venue capture readers for the later window as well.
        for v in DEFAULT_FEES:
            self.pair(v, START + 6900, 10)
        self.assertEqual(self.tick(close + 60)["scenarios"][61]["decisions"], 0)
        self.send(
            kind="bar",
            topic="QQQ.hourly",
            closed_at=close,
            known_at=close + 2,
            open=100,
            high=102,
            low=99,
            close=101,
        )
        self.assertEqual(self.tick(close + 65)["scenarios"][61]["decisions"], 1)
        self.assertEqual(self.tick(close + 80)["scenarios"][66]["decisions"], 0)

    def test_all_catalog_ids_join_from_scoped_feed_facts(self):
        from trading.scenarios.evidence import CONDITIONS

        topics = {}
        for sid, deps in requirements().items():
            for topic in deps:
                topics.setdefault(topic, {})
            for field in CONDITIONS.get(sid, ("registered_trigger",)):
                topics[deps[0]][f"s{sid}.{field}"] = True
        self.send(
            kind="window",
            event="batch",
            instrument="fixture",
            venue="paper",
            unit="units",
            currency="GBP",
            spec_version="all-contracts-test",
            quantity=4,
            entry=START + 600,
            exit=START + 1200,
        )
        for topic, facts in topics.items():
            self.send(
                kind="frame",
                event="batch",
                topic=topic,
                source="fixture",
                known_at=START + 1,
                valid_until=START + 600,
                facts=facts,
                features={},
                quality="complete",
            )
        self.assertEqual(self.tick(START + 2)["decisions"], 100)
        self.assertEqual(self.tick(START + 3)["enrollments"], {"accepted": 100})
        for sid in requirements():
            self.send(
                kind="outcome",
                event=f"batch#{sid}",
                known_at=START + 1201,
                coverage="incomplete",
                reason="missing_quotes",
                source="fixture",
            )
        self.assertEqual(self.tick(START + 1210)["outcomes"], {"incomplete": 100})

    def test_native_hour_candles_warmup_and_signal_issuance(self):
        from trading.scenarios.forward_btc import collect_marks
        from trading.scenarios.forward_hourly import candle, hourly_decisions

        for v in DEFAULT_FEES:
            self.pair(v, START - 1, 61)
        for offset in (1200, 2400, 3600):
            collect_marks(self.db, self.caps, START + offset, START)
        candle(self.db, self.caps, START + 3601, START)
        bar = json.loads(
            self.db.execute(
                "SELECT data FROM bars WHERE topic='btc.hourly'"
            ).fetchone()[0]
        )
        self.assertAlmostEqual(bar["volume"], 0.6)
        self.assertEqual(bar["open"], 100000)
        for i in range(2, 55):
            price = 100000 + i * 100
            b = {
                "open": price - 50,
                "close": price,
                "low": price - 100,
                "high": price + 50,
                "volume": 1,
            }
            self.db.execute(
                "INSERT INTO bars VALUES ('btc.hourly',?,?,?)",
                (START + i * 3600, START + i * 3600, json.dumps(b)),
            )
        hourly_decisions(self.db, START + 54 * 3600 + 5, [0.02], DEFAULT_FEES)
        r = self.db.execute("SELECT * FROM decisions WHERE sid=1").fetchone()
        self.assertEqual(json.loads(r["plan"])["arm"], "signal")
        self.assertEqual(r["entry"], START + 55 * 3600)
        self.assertLess(r["issued"], r["entry"])
        count = self.db.execute("SELECT count(*) FROM decisions").fetchone()[0]
        hourly_decisions(self.db, START + 54 * 3600 + 60, [0.02], DEFAULT_FEES)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM decisions").fetchone()[0], count
        )

    def test_nightly_training_waits_for_fresh_nonoverlapping_windows_and_shadow(self):
        def example(i):
            now = START + i * 86400
            ledger.decide(
                self.db,
                sid=1,
                scope=["test"],
                event=str(i),
                now=now,
                entry=now + 5,
                due=now + 300,
                features={"x": i % 2},
                plan={"source": "fixture"},
            )
            row = self.db.execute(
                "SELECT * FROM decisions WHERE event=?", (str(i),)
            ).fetchone()
            ledger.resolve(
                self.db, row, now + 300, "complete", {}, 100.0 if i % 2 else -100.0, 0.0
            )
            self.db.commit()
            return row

        with patch.multiple(ledger, MIN_FIT=5, MIN_NEW=3, MIN_DAYS=3, MIN_SHADOW=4):
            for i in range(5):
                example(i)
            self.assertEqual(self.tick(START + 4 * 86400, "train")["models"], {})
            now = START + 4 * 86400 + 301
            self.assertEqual(self.tick(now, "train")["models"], {"candidate": 1})
            self.assertEqual(self.tick(now, "train")["state"], [])
            for i in range(5, 9):
                row = example(i)
                self.assertIsNotNone(row["candidate"])
                self.assertIsNone(row["incumbent"])
            res = self.tick(START + 8 * 86400 + 301, "train")
            self.assertTrue(res["state"][0]["review"]["passed"])
            self.assertEqual(res["models"], {"candidate": 1, "incumbent": 1})
            self.assertIsNotNone(example(9)["incumbent"])
