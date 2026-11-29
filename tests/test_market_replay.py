from decimal import Decimal as D
from io import StringIO
import unittest

from trading.engine import Instrument, Market
from trading.market_replay import replay


INSTRUMENT = Instrument("SIM/USD", Market.EQUITY, "USD")
QUOTES = """timestamp,bid,ask
2026-11-27T10:00:00Z,99.50,100
2026-11-27T10:00:10Z,100,100.50
2026-11-27T10:01:00Z,103,103.50
"""
ORDERS = """timestamp,order_id,side,quantity
2026-11-27T09:59:59Z,early,buy,1
2026-11-27T10:00:04Z,entry,buy,2
2026-11-27T10:00:41Z,old,sell,1
2026-11-27T10:01:00Z,exit,sell,2
"""


class MarketReplayTests(unittest.TestCase):
    def test_fills_at_observed_bid_and_ask_and_records_rejections(self):
        report = replay(StringIO(QUOTES), StringIO(ORDERS), instrument=INSTRUMENT)
        first, entry, stale, exit_order = report["orders"]
        self.assertEqual(first["reason"], "Missing order quote")
        self.assertIsNone(first["quote_timestamp"])
        self.assertEqual(entry["fill_price"], D("100"))
        self.assertIn("Stale", stale["reason"])
        self.assertEqual(exit_order["fill_price"], D("103"))
        self.assertEqual((report["filled_orders"], report["rejected_orders"]), (2, 2))
        self.assertEqual(report["fees_usd"], D("0.406"))
        self.assertEqual(report["ending_position"], D("0"))
        self.assertEqual(report["net_change_usd"], D("5.594"))
        self.assertEqual(report["max_drawdown_fraction"], D("0.00012"))

    def test_late_malformed_quotes_are_reported_even_without_more_orders(self):
        quotes = QUOTES + "2026-11-27T10:00:59Z,103,103.50\n"
        with self.assertRaisesRegex(ValueError, "quotes row 5.*ascending order"):
            replay(StringIO(quotes), StringIO(ORDERS.splitlines()[0] + "\n"), instrument=INSTRUMENT)

    def test_multiple_utc_dates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "single UTC date"):
            replay(StringIO(QUOTES), StringIO(ORDERS.replace("2026-11-27", "2026-11-28")),
                   instrument=INSTRUMENT)

    def test_zone_offset_is_required(self):
        with self.assertRaisesRegex(ValueError, "UTC offset"):
            replay(StringIO(QUOTES.replace("Z", "")), StringIO(ORDERS), instrument=INSTRUMENT)
