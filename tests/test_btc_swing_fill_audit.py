import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.btc_swing_fill_audit import candle_costs, endpoint, quote_histories
from trading.btc_swing_single_position import D, iso


class SwingFillAuditTests(unittest.TestCase):
    def test_candle_attribution_reconciles_price_move_and_costs(self):
        candles = {0: (D("100000"),), 3600: (D("110000"),)}
        trade = {"entry_utc": iso(0), "exit_utc": iso(3600), "pnl_usd": "9.727003"}
        result = candle_costs(candles, trade)
        self.assertEqual(result["gross_price_move_usd"], D(10))
        self.assertEqual(result["gross_price_move_usd"]-result["fees_usd"]-result["slippage_usd"],
                         result["net_usd"])

    def test_fill_checks_both_venues_and_uses_later_book_for_latency(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.csv"
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("available_at_us", "source_received_at_us", "venue", "instrument",
                                 "bid", "ask", "bid_size_btc", "ask_size_btc"))
                for venue in ("coinbase", "kraken"):
                    for offset in (1, 2):
                        writer.writerow(((3600 + offset) * 10**6, (3600 + offset) * 10**6, venue,
                                         "BTC/USD", 100000, 100001 + offset, "0.01", "0.01"))
            histories = quote_histories([path], {3600})
        first = endpoint(histories, "coinbase", 3600, 1, "buy")
        self.assertTrue(first["fresh_paired_quotes"])
        self.assertEqual(first["status"], "filled")
        self.assertEqual(first["price"], D(100003))
        late = endpoint(histories, "coinbase", 3600, 5, "buy")
        self.assertFalse(late["fresh_paired_quotes"])
        self.assertEqual(late["reason"], "stale_execution_quote")
