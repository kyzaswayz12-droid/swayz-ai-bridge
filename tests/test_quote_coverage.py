from datetime import date, datetime, timezone
import csv
import gzip
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.quote_coverage import build_archive


class QuoteCoverageTests(unittest.TestCase):
    def test_snapshot_uses_last_update_and_becomes_available_after_second(self):
        day = date(2026, 11, 1)
        base = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()) * 1_000_000
        header = ("exchange", "symbol", "timestamp", "local_timestamp", "ask_amount",
                  "ask_price", "bid_price", "bid_amount")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "kraken-2026-11-01.csv.gz"
            with gzip.open(path, "wt", newline="") as source:
                writer = csv.writer(source)
                writer.writerow(header)
                for offset, bid, ask in [(100, "98", "100"), (900, "99", "101"), (1000, "100", "102"),
                                         (55_000_000, "99", "101"), (118_000_000, "101", "103"),
                                         (118_900_000, "104", "102")]:
                    writer.writerow(("kraken", "BTC/USD", base + offset, base + offset, "1", ask, bid, "2"))
            output = StringIO()
            coverage = build_archive([path], output, day)
        rows = list(csv.DictReader(StringIO(output.getvalue())))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["bid"], "100")
        self.assertEqual(int(rows[0]["available_at_us"]), base + 1_000_000)
        self.assertEqual(rows[0]["split"], "held_out")
        self.assertEqual(coverage["days"][0]["invalid_price_rows"], 1)
        self.assertEqual(coverage["days"][0]["minute_moves"], 0)
        ny = [row for row in coverage["by_local_hour"]
              if row["zone"] == "America/New_York" and row["local_hour"] == 20]
        self.assertEqual(ny[0]["day_type"], "weekend")
        self.assertEqual(ny[0]["quote_seconds"], 2)
