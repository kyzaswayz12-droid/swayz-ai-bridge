from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.btc_execution_stress import category, load_cohort


class ExecutionStressTests(unittest.TestCase):
    def test_cohorts_keep_only_eligible_dates(self):
        model = {"training": {"fit_days": ["2026-06-01"]},
                 "validation": {"by_date_size_and_hour": {"day": {"2026-07-01": {}}}}}
        with TemporaryDirectory() as directory:
            data = Path(directory) / "features.csv"
            header = "available_at_utc,venue,split\n"
            data.write_text(header + "2026-06-01T01:00:00+00:00,coinbase,fit\n"
                            + "2026-07-01T01:00:00+00:00,coinbase,validation\n"
                            + "2026-08-01T00:00:00+00:00,kraken,validation\n"
                            + "2026-08-01T01:00:00+00:00,kraken,validation\n", encoding="utf-8")
            for cohort, expected in (("new_dates", "2026-08-01"), ("new_seconds", "2026-07-01")):
                with self.subTest(cohort=cohort):
                    windows = load_cohort(data, model, cohort)
                    self.assertEqual([at.date().isoformat() for at, _ in windows], [expected])
            with data.open("a", encoding="utf-8") as stream:
                stream.write("2026-09-01T01:00:00+00:00,coinbase,validation\n")
            with self.assertRaisesRegex(ValueError, "reserved"):
                load_cohort(data, model, "new_dates")

    def test_stress_categories_keep_simulator_rejection_reason(self):
        self.assertEqual(category({"status": "sit_out", "reason": "stale_execution_quote"}), "stale_quote")
        self.assertEqual(category({"status": "sit_out", "reason": "wide_spread"}), "wide_spread")
        self.assertEqual(category({"status": "partial"}), "partial")
