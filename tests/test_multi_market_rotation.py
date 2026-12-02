import sqlite3
import unittest

import pandas as pd

from trading.scenarios.forward_rotation import CAPITAL, HOUR, rebalance, tick
from trading.scenarios.market_rotation import decisions, scores


class RotationTests(unittest.TestCase):
    def test_past_only(self):
        days = pd.date_range("2020-01-01", periods=140)
        data = pd.DataFrame({"BTC": [100+i+10*(i%8) for i in range(140)]}, index=days)
        historical = scores(data.iloc[:100])
        pd.testing.assert_frame_equal(scores(data).iloc[:100], historical)
        self.assertFalse(historical.iloc[:30].notna().any().any())
        pred = pd.DataFrame({"BTC": [.02, .02], "ETH": [.01, .025]}, index=days[:2])
        self.assertEqual([r["target"] for r in decisions(pred, {"BTC": .008, "ETH": .008})],
                         ["BTC", "BTC"])

    def test_forward_retries_gaps_stale_quotes_and_delayed_fills(self):
        db = sqlite3.connect(":memory:")
        def observe(hour, stale=False):
            t = HOUR * hour
            q = [100, 101, 50, 50, t - (200 if stale else 0)]
            return tick(db, t, {"BTC": q, "ETH": q}, {})
        first = observe(1)
        self.assertEqual(first, observe(1, True))
        self.assertEqual(first["accounts"]["BTC_hold"]["positions"], {"cash": CAPITAL})
        self.assertEqual(observe(2)["accounts"]["BTC_hold"]["fill"], "filled")
        r = observe(3)
        self.assertLess(r["accounts"]["BTC_hold"]["last_fill_vs_holding_usd"], 0)
        self.assertEqual(observe(5)["regime"], {})
        r = observe(6, True)
        self.assertIsNone(r["accounts"]["BTC_hold"]["equity_bid_usd"])
        self.assertEqual(r["unavailable"]["BTC"], "stale_or_future")

    def test_forward_observations_learn_then_trade(self):
        db = sqlite3.connect(":memory:")
        for i in range(1, 35):
            p = 1.02 ** i
            r = tick(db, HOUR*i, {"ETH": [p, p, 2000, 2000, HOUR*i]}, {})
        self.assertGreaterEqual(r["training"]["ETH/up"][0], 30)
        self.assertIn("ETH", r["accounts"]["crypto"]["positions"])

    def test_atomic_depth_and_both_legs(self):
        pos = {"BTC": 1}
        books = {"BTC": [100, 102, 2, 1, 1], "ETH": [49, 50, 5, 1, 1]}
        self.assertEqual(rebalance(pos, {"ETH": 1}, books), (pos, "insufficient_ask_size"))
        books["ETH"][3] = 5
        filled, status = rebalance(pos, {"ETH": 1}, books)
        self.assertEqual(status, "filled")
        self.assertAlmostEqual(filled["ETH"], 100 * .992 / (50 * 1.008))
