import csv
from decimal import Decimal
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading.live_market_capture import BOOK_FIELDS, TRADE_FIELDS
from trading.live_paper_score import MINUTE, market_inputs


class CaptureRotationTests(TestCase):
    def write_capture(self, root, start, connection, sequence, end, trade_amount):
        stem = root / f"coinbase-{start}-{connection}-{sequence}"
        with gzip.open(stem.with_suffix(".book.csv.gz"), "wt", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(BOOK_FIELDS)
            for at, snapshot, side, price in ((start, "true", "bid", 99), (start, "true", "ask", 100),
                                               (end, "false", "bid", 99)):
                writer.writerow(("coinbase", "BTC-USD", at, at, snapshot, side, price, 1))
        with gzip.open(stem.with_suffix(".trades.csv.gz"), "wt", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(TRADE_FIELDS)
            writer.writerow(("coinbase", "BTC-USD", start + 100, start + 100, sequence, 100, trade_amount))

    def test_contiguous_rotations_sum_trade_volume_across_files(self):
        minute_end = 2 * MINUTE - 1
        boundary = MINUTE + MINUTE // 2
        probes = {minute_end - MINUTE, boundary - 1, minute_end}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_capture(root, MINUTE - 5, "a" * 32, 0, boundary - 2, "0.1")
            self.write_capture(root, boundary, "a" * 32, 1, minute_end + 10, "0.2")
            books, volumes = market_inputs(root, probes, {minute_end})
            self.assertIsNotNone(books["coinbase"].get(boundary - 1))
            self.assertEqual(volumes["coinbase", minute_end], Decimal("0.3"))

    def test_reconnect_or_missing_segment_cannot_claim_continuous_coverage(self):
        minute_end = 2 * MINUTE - 1
        boundary = MINUTE + MINUTE // 2
        for connection, sequence in (("b" * 32, 1), ("a" * 32, 2)):
            with self.subTest(connection=connection, sequence=sequence), TemporaryDirectory() as directory:
                root = Path(directory)
                self.write_capture(root, MINUTE - 5, "a" * 32, 0, boundary - 2, "0.1")
                self.write_capture(root, boundary, connection, sequence, minute_end + 10, "0.2")
                _, volumes = market_inputs(root, {minute_end - MINUTE, minute_end}, {minute_end})
                self.assertNotIn(("coinbase", minute_end), volumes)
