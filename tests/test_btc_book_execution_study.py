from decimal import Decimal
from pathlib import Path
import csv
import gzip
import tempfile
import unittest

from trading.btc_book_execution_study import SECOND, WAIT, print_touches


class BookExecutionStudyTests(unittest.TestCase):
    def test_print_touch_through_and_expiry(self):
        slot = 100 * SECOND
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / f"coinbase-{slot}-aaaaaaaa-1.trades.csv.gz"
            with gzip.open(path, "wt", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("exchange", "local_timestamp", "price"))
                writer.writerows([("coinbase", slot - 1, "98"),
                                  ("coinbase", slot + 1, "100"),
                                  ("coinbase", slot + 2, "99.96"),
                                  ("coinbase", slot + 3, "99.95"),
                                  ("coinbase", slot + WAIT * SECOND, "98")])
            observed = print_touches(root, {slot: Decimal(100), slot + 3: Decimal(99)})
            self.assertEqual(observed["coinbase"][slot], {"touch": slot + 1, "through": slot + 3})
            self.assertEqual(observed["coinbase"][slot + 3]["through"], slot + WAIT * SECOND)
            self.assertEqual(observed["kraken"][slot], {})
