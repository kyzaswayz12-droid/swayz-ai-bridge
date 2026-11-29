from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from trading.market_sources import bls_observations, coinbase_book, compare_btc_usd, kraken_spreads


class MarketSourcesTests(TestCase):
    @patch("trading.market_sources.fetch_json")
    def test_coinbase_reads_top_of_book_and_preserves_exchange_time(self, fetch):
        fetch.return_value = {
            "bids": [["100", "1.5", 2]], "asks": [["102", "2", 1]],
            "time": "2026-11-29T00:47:15.475714544Z",
        }
        quote = coinbase_book("BTC-USD")
        self.assertEqual((quote["bid"], quote["ask"]), ("100", "102"))
        self.assertEqual(quote["timestamp"], "2026-11-29T00:47:15.475714+00:00")
        self.assertTrue(fetch.call_args.args[0].endswith("/BTC-USD/book?level=1"))
        fetch.return_value["auction_mode"] = True
        with self.assertRaisesRegex(ValueError, "auction mode"):
            coinbase_book("BTC-USD")

    def test_comparison_suppresses_the_price_gap_for_stale_or_misaligned_quotes(self):
        now = datetime.now(timezone.utc)
        recent = {"timestamp": (now - timedelta(seconds=1)).isoformat(), "bid": "99", "ask": "101"}
        kraken = {"source": "Kraken Spot", "venue_pair": "XXBTZUSD",
                  "retrieved_at_utc": now.isoformat(), "quotes": [recent]}
        coinbase = {"source": "Coinbase Exchange", "product": "BTC-USD",
                    "bid": "100", "ask": "102", "timestamp": recent["timestamp"]}
        with patch("trading.market_sources.kraken_spreads", return_value=kraken), \
             patch("trading.market_sources.coinbase_book", return_value=coinbase):
            result = compare_btc_usd()
            self.assertTrue(result["comparable"])
            self.assertEqual(result["coinbase_vs_kraken_midpoint_bps"], "100.00")

            coinbase["timestamp"] = (now - timedelta(seconds=9)).isoformat()
            result = compare_btc_usd()
            self.assertIsNone(result["coinbase_vs_kraken_midpoint_bps"])
            self.assertEqual(result["issues"], ["Venue quote timestamps are too far apart"])

            coinbase["timestamp"] = (now - timedelta(seconds=30)).isoformat()
            result = compare_btc_usd()
            self.assertFalse(result["comparable"])
            self.assertIn("Coinbase Exchange quote is stale", result["issues"])

    @patch("trading.market_sources.fetch_json")
    def test_kraken_preserves_decimal_quotes_and_equal_timestamp_order(self, fetch):
        fetch.return_value = {"error": [], "result": {
            "XXBTZUSD": [[1688671834, "30292.10000", "30297.50000"],
                         [1688671834, "30292.10000", "30296.70000"]],
            "last": 1688672106,
        }}
        result = kraken_spreads("BTC/USD")
        self.assertEqual(result["venue_pair"], "XXBTZUSD")
        self.assertEqual([quote["ask"] for quote in result["quotes"]], ["30297.50000", "30296.70000"])
        self.assertTrue(result["quotes"][0]["timestamp"].endswith("+00:00"))
        self.assertTrue(fetch.call_args.args[0].endswith("pair=BTC%2FUSD"))

    @patch("trading.market_sources.fetch_json")
    def test_kraken_rejects_crossed_quotes(self, fetch):
        fetch.return_value = {"error": [], "result": {"XXBTZUSD": [[1688671834, "105", "100"]]}}
        with self.assertRaisesRegex(ValueError, "Invalid or out-of-order"):
            kraken_spreads("XBTUSD")

    @patch("trading.market_sources.fetch_json")
    def test_bls_preserves_original_data_and_excludes_it_from_replay(self, fetch):
        observation = {"year": "2026", "period": "M02", "value": "324.5", "footnotes": [{}]}
        fetch.return_value = {"status": "REQUEST_SUCCEEDED", "Results": {"series": [
            {"seriesID": "CUUR0000SA0", "data": [observation]},
        ]}}
        result = bls_observations("CUUR0000SA0")
        self.assertEqual(result["observations"], [observation])
        self.assertFalse(result["point_in_time_replay_eligible"])
