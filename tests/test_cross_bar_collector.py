import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from trading.scenarios import cross_bar_collector as bars


class FeedTest(unittest.TestCase):
    @patch.dict(os.environ, APCA_API_KEY_ID="fixture", APCA_API_SECRET_KEY="fixture")
    @patch.object(bars, "get")
    def test_qqq_requires_a_complete_hour_inside_the_session(self, get):
        end = int(datetime(2026, 12, 2, 17, tzinfo=timezone.utc).timestamp())
        rows = [dict(t=datetime.fromtimestamp(t, timezone.utc).isoformat(),
                     o=10, l=9, h=12, c=11, v=2) for t in range(end-3600, end, 60)]
        get.return_value = {"bars": {"QQQ": rows}}
        self.assertEqual(list(bars.qqq(end))[0]["volume"], 120)
        rows.pop(20)
        self.assertEqual(list(bars.qqq(end)), [])
        get.reset_mock()
        self.assertEqual(list(bars.qqq(end - 7200)), [])
        get.assert_not_called()

    @patch.object(bars, "get")
    def test_kraken_excludes_current_hour(self, get):
        end = 20 * bars.HOUR
        rows = [[end-i*3600, 10, 12, 9, 11, 10, 1, 5] for i in reversed(range(10))]
        get.return_value = {"error": [], "result": {"XETHZUSD": rows}}
        self.assertEqual([r["closed_at"] for r in bars.eth(end)],
                         list(range(end - 6*3600, end+1, 3600)))

    def test_yield_revisions_keep_actual_receipt_times(self):
        import sqlite3
        from trading.scenarios.yield_observer import observe

        end = int(datetime(2026, 12, 2, 17, tzinfo=timezone.utc).timestamp())
        row = dict(observation_date="2026-12-01", DGS2="4", DGS10=".")
        with sqlite3.connect(":memory:") as db:
            for offset, value in enumerate(("4", "4", "4.1", "4")):
                observe(db, [dict(row, DGS2=value)], end+offset)
            self.assertEqual(db.execute("SELECT rate,received FROM yields ORDER BY received").fetchall(),
                             [(4, end), (4.1, end+2), (4, end+3)])
