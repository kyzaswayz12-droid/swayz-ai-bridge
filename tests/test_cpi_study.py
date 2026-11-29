from datetime import date, datetime
from decimal import Decimal
import unittest

from trading.cpi_study import comparison_time, release_dates, summaries


class CpiStudyTests(unittest.TestCase):
    def test_archive_uses_release_year_and_ignores_duplicate_and_non_html_links(self):
        html = """
        <a href="/news.release/archives/cpi_01132026.htm">December 2025</a>
        <a href="/news.release/archives/cpi_01132026.htm">Duplicate</a>
        <a href="/news.release/archives/cpi_12182025.htm">November 2025</a>
        <a href="/news.release/archives/cpi_02132026.pdf">PDF</a>
        <a href="/news.release/archives/cpi_02132026.htm">January 2026</a>
        """
        self.assertEqual(release_dates(html, 2026), [date(2026, 1, 13), date(2026, 2, 13)])

    def test_control_matches_eastern_wall_time_across_daylight_saving(self):
        release = datetime.fromisoformat("2026-03-11T12:30:00+00:00")
        self.assertEqual(comparison_time(release).isoformat(), "2026-03-04T13:30:00+00:00")

    def test_summary_uses_only_matched_windows_and_preserves_zero_moves(self):
        def window(*values):
            return {"post_release": [
                {} if value is None else {"price_change_percent": Decimal(value)}
                for value in values
            ]}

        result = summaries([
            {"release_window": window("1", "0", None), "comparison_window": window("-0.5", "0", "3")},
            {"release_window": window("-2", "0.1", None), "comparison_window": window("1", None, "-2")},
        ])
        self.assertEqual(result[0]["matched_pairs"], 2)
        self.assertEqual(result[0]["release_median_absolute_percent"], Decimal("1.5"))
        self.assertEqual(result[0]["comparison_median_absolute_percent"], Decimal("0.75"))
        self.assertEqual(result[0]["release_moves_up"], 1)
        self.assertEqual(result[0]["release_larger_absolute_moves"], 2)
        self.assertEqual(result[1]["matched_pairs"], 1)
        self.assertEqual(result[1]["release_median_absolute_percent"], Decimal("0"))
        self.assertEqual(result[2], {"minutes": 15, "matched_pairs": 0})
