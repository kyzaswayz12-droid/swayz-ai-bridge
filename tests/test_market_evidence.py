import tempfile
from pathlib import Path
import unittest

from trading.market_evidence import DAY_US, MIB, copy_pair, retention


class EvidenceTests(unittest.TestCase):
    def test_retention_requires_a_day_on_each_venue(self):
        counts = [("coinbase", 0, 10 * MIB, None, None),
                  ("coinbase", DAY_US, 10 * MIB, None, None),
                  ("kraken", 0, 10 * MIB, None, None)]
        self.assertIsNone(retention(counts, 512, 7)["projected_days"])
        counts.append(("kraken", DAY_US, 10 * MIB, None, None))
        self.assertEqual(retention(counts, 512, 7)["projected_days"], 12.8)

    def test_copies_survive_removal_from_rolling_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "evidence"
            target.mkdir()
            book = root / "book.gz"
            prints = root / "trades.gz"
            book.write_bytes(b"book")
            prints.write_bytes(b"prints")
            copy_pair(target, book, prints)
            book.unlink()
            prints.unlink()
            self.assertEqual((target / book.name).read_bytes(), b"book")
            self.assertEqual((target / prints.name).read_bytes(), b"prints")
