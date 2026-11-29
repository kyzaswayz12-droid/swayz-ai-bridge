import unittest
from unittest.mock import patch
from pathlib import Path

from trading.btc_event_coverage import feed_check, coverage_summary, seed_check
from trading.market_evidence_watchdog import alert

SECONDS = 1_000_000


class CoverageTests(unittest.TestCase):
    def test_internal_gap_and_last_update_age_are_independent(self):
        stamps = [i * SECONDS for i in range(1201)]
        self.assertTrue(feed_check(stamps, 0, 600 * SECONDS, 1200 * SECONDS, "book")["complete"])
        outage = [i for i in stamps if not 100 * SECONDS <= i < 145 * SECONDS]
        verdict = feed_check(outage, 0, 600 * SECONDS, 1200 * SECONDS, "book")
        self.assertFalse(verdict["complete"])
        self.assertEqual(verdict["age_seconds"], 0)
        stale = [i for i in stamps if not 598 * SECONDS <= i < 602 * SECONDS]
        self.assertFalse(feed_check(stale, 0, 600 * SECONDS, 1200 * SECONDS, "book")["complete"])

    def test_missing_legs_stay_in_stress_denominator(self):
        common = {"primary": True, "event": "buy", "spread_bps": None, "volatility_bps": None}
        rows = [{**common, "complete": True, "all_in_bps": 11}, {**common, "complete": False}]
        result = coverage_summary(rows)
        self.assertEqual(result["unauditable"]["count"], 1)
        self.assertEqual(result["missing_cost_stress_bucket_bps"], 15)
        self.assertEqual(result["stressed_mean_cost_bps"], 13)

    def test_challenge_flags_all_twelve_gaps_including_volatile_hour(self):
        from decimal import Decimal
        from types import SimpleNamespace
        def books(_, probes, __):
            data = {}
            for t in probes:
                price = Decimal(200 if 7200 * SECONDS <= t < 10800 * SECONDS and t // (60 * SECONDS) % 2 else 100)
                data[t] = SimpleNamespace(received_us=t, bids=[(price, 1)], asks=[(price, 1)])
            return {"coinbase": data, "kraken": data}, {}
        def receipts(_, start, end):
            stamps = set(range(start, end + SECONDS, SECONDS))
            return {(v, f): stamps for v in ("coinbase", "kraken") for f in ("book", "trades")}
        with patch("trading.btc_event_coverage.market_inputs", books), patch("trading.btc_event_coverage.receipts", receipts):
            result = seed_check(Path("."), 0, 37800)
        self.assertEqual(result["most_volatile_hour"], 7200)
        self.assertTrue(result["all_seeded_windows_flagged"])
        self.assertEqual(result["newly_flagged"], 12)

    def test_watchdog_deduplicates_then_rearms(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "copy-heartbeats").write_text("100\n")
            webhook = path / "webhook"
            webhook.write_text("https://hooks.slack.com/services/example")
            with patch("trading.market_evidence_watchdog.urlopen") as send:
                response = send.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = b"ok"
                alert(path, webhook, 1001)
                alert(path, webhook, 1100)
                self.assertEqual(send.call_count, 1)
                (path / "copy-heartbeats").write_text("1200\n")
                alert(path, webhook, 1201)
                alert(path, webhook, 2200)
                self.assertEqual(send.call_count, 2)
