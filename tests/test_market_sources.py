from unittest import TestCase
from unittest.mock import patch

from trading.market_sources import bls_observations, kraken_spreads


class MarketSourcesTests(TestCase):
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
