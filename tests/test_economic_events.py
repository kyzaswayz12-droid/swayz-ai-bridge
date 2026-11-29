from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
import unittest
from unittest.mock import patch

from trading.economic_events import coinbase_trade_reaction, market_reaction, parse_cpi_release


SUMMER = """<h1>Consumer Price Index News Release</h1><pre>
Transmission of material in this release is embargoed until
8:30 a.m. (ET) Tuesday, July 14, 2026 USDL-26-1191

CONSUMER PRICE INDEX - JUNE 2026

The Consumer Price Index for All Urban Consumers (CPI-U) decreased 0.4 percent
on a seasonally adjusted basis in June. Over the last 12 months, the all items
index increased 3.5 percent before seasonal adjustment.
</pre>"""


class CpiReleaseTests(unittest.TestCase):
    def test_explicitly_unavailable_annual_cpi_does_not_hide_monthly_release(self):
        html = SUMMER.replace(
            "Over the last 12 months, the all items\nindex increased 3.5 percent before seasonal adjustment.",
            "BLS cannot publish 12-month percent changes for June 2026 for indexes with missing data.",
        )
        release = parse_cpi_release(html, date(2026, 7, 14))
        self.assertEqual(release.monthly_change_percent_sa, Decimal("-0.4"))
        self.assertIsNone(release.annual_change_percent_nsa)

    @patch("trading.market_sources.fetch_json")
    def test_coinbase_reaction_uses_closes_only_after_their_minute_ends(self, fetch):
        release = parse_cpi_release(SUMMER, date(2026, 7, 14))
        event_second = int(release.published_at_utc.timestamp())
        fetch.return_value = [
            [event_second + 900, 70, 80, 72, 80, 12],
            [event_second + 840, 95, 105, 101, 98, 8],
            [event_second, 100, 104, 100, 102, 5],
            [event_second - 60, 90, 100, 91, 100, 9],
            [event_second - 120, 92, 97, 92, 95, 5],
        ]
        reaction = coinbase_trade_reaction(release, "BTC-USD")
        self.assertEqual(reaction["pre_release"]["close"], Decimal("100"))
        one, five, fifteen = reaction["post_release"]
        self.assertEqual(one["price_change_percent"], Decimal("2"))
        self.assertEqual(five["status"], "missing_candle")
        self.assertEqual(fifteen["price_change_percent"], Decimal("-2"))
        self.assertIn("granularity=60", fetch.call_args.args[0])
        self.assertIs(fetch.call_args.kwargs["parse_float"], Decimal)

    def test_publication_time_observes_eastern_daylight_saving(self):
        summer = parse_cpi_release(SUMMER, date(2026, 7, 14))
        self.assertEqual(summer.published_at_utc.isoformat(), "2026-07-14T12:30:00+00:00")
        self.assertEqual(summer.observation_month, "2026-06")
        self.assertEqual(summer.monthly_change_percent_sa, Decimal("-0.4"))
        self.assertEqual(summer.annual_change_percent_nsa, Decimal("3.5"))
        self.assertIsNone(summer.as_of(summer.published_at_utc - timedelta(microseconds=1)))
        self.assertIs(summer.as_of(summer.published_at_utc), summer)

        winter_html = SUMMER.replace("Tuesday, July 14", "Friday, February 13").replace("JUNE 2026", "JANUARY 2026")
        winter = parse_cpi_release(winter_html, date(2026, 2, 13))
        self.assertEqual(winter.published_at_utc.isoformat(), "2026-02-13T13:30:00+00:00")

    def test_archive_must_match_requested_date(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            parse_cpi_release(SUMMER, date(2026, 7, 13))

    def test_event_windows_do_not_use_quotes_after_the_cutoff(self):
        quotes = StringIO("""timestamp,bid,ask
2026-07-14T12:29:55Z,99,101
2026-07-14T12:30:00Z,107,109
2026-07-14T12:30:55Z,101,103
2026-07-14T12:31:01Z,198,202
2026-07-14T12:45:00Z,97,99
""")
        reaction = market_reaction(parse_cpi_release(SUMMER, date(2026, 7, 14)), quotes)
        self.assertEqual(reaction["pre_release"]["midpoint"], Decimal("100"))
        one, five, fifteen = reaction["post_release"]
        self.assertEqual(one["midpoint_change_percent"], Decimal("2"))
        self.assertEqual(five["status"], "missing_fresh_quote")
        self.assertEqual(fifteen["midpoint_change_percent"], Decimal("-2"))
