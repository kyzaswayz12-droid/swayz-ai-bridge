import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from trading.capture_storage import ArchiveCapacityError, CaptureStorage


class CaptureStorageTests(unittest.TestCase):
    def test_evicts_oldest_complete_session_and_keeps_unrelated_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            book = root / "coinbase-1-deadbeef.book.csv.gz"
            trades = root / "coinbase-1-deadbeef.trades.csv.gz"
            other = root / "keep.txt"
            interrupted = root / "coinbase-0-deadbeef.book.csv.gz.part"
            for path in (book, trades, other, interrupted):
                path.write_bytes(b"x" * 48)
            with CaptureStorage(root, limit=100).locked() as storage:
                target = root / "kraken-2-deadbeef.book.csv.gz.part"
                with storage.open(target) as stream:
                    stream.write("record\n")
                self.assertLessEqual(storage.used, 100)
                self.assertFalse(book.exists())
                self.assertFalse(trades.exists())
                self.assertFalse(interrupted.exists())
                self.assertTrue(other.exists())
                with gzip.open(target, "rt") as stream:
                    self.assertEqual(stream.read(), "record\n")

    def test_refuses_to_exceed_cap_when_only_active_data_remains(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with CaptureStorage(root, limit=12).locked() as storage:
                target = root / "kraken-2-deadbeef.book.csv.gz.part"
                with self.assertRaises(ArchiveCapacityError):
                    with storage.open(target) as stream:
                        stream.write("record\n")
                self.assertLessEqual(target.stat().st_size, 12)
                storage.discard(target)
                self.assertEqual(storage.used, 0)
