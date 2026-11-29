import csv
from decimal import Decimal
import gzip
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading.depth_replay import sample_books
from trading.live_market_capture import BOOK_FIELDS, Feed, capture_session, kraken_checksum, paper_check


class MarketCaptureTests(unittest.TestCase):
    def test_coinbase_rows_replay_without_future_updates(self):
        source = Feed("coinbase")
        snapshot = {"type": "snapshot", "product_id": "BTC-USD",
                    "bids": [["99", "1"]], "asks": [["100", "2"]]}
        update = {"type": "l2update", "product_id": "BTC-USD", "changes": [["sell", "100", "0.5"]]}
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(BOOK_FIELDS)
        writer.writerows(source.receive(snapshot, 10)[0])
        writer.writerows(source.receive({**update, "changes": [["buy", "99", "1.5"]]}, 11)[0])
        writer.writerows(source.receive(update, 20)[0])
        stream.seek(0)
        books = sample_books(stream, "coinbase", (9, 19, 20))
        self.assertIsNone(books[9])
        self.assertEqual(books[19].asks[0][1], Decimal("2"))
        self.assertEqual(books[20].asks[0][1], Decimal("0.5"))

    def test_kraken_rejects_bad_checksum_and_requires_new_snapshot(self):
        d = Decimal
        source = Feed("kraken")
        book = {"bid": {d("99.0"): d("1.000")}, "ask": {d("100.0"): d("2.000")}}
        payload = {"symbol": "BTC/USD", "bids": [{"price": d("99.0"), "qty": d("1.000")}],
                   "asks": [{"price": d("100.0"), "qty": d("2.000")}], "checksum": kraken_checksum(book)}
        snapshot = {"channel": "book", "type": "snapshot", "data": [payload]}
        self.assertEqual(len(source.receive(snapshot, 10)[0]), 2)
        update = {**snapshot, "type": "update", "data": [{**payload, "checksum": 0}]}
        with self.assertRaisesRegex(ValueError, "checksum"):
            source.receive(update, 20)
        self.assertEqual(source.book, book)
        with self.assertRaisesRegex(ValueError, "before snapshot"):
            Feed("kraken").receive(update, 20)

    def test_paper_check_requires_both_books(self):
        with TemporaryDirectory() as directory:
            paths = {venue: Path(directory) / f"{venue}.gz" for venue in ("coinbase", "kraken")}
            for path in paths.values():
                with gzip.open(path, "wt", newline="") as stream:
                    csv.writer(stream).writerow(BOOK_FIELDS)
            result = paper_check(paths["coinbase"], paths["kraken"], 1)
        self.assertEqual({row["reason"] for row in result.values()}, {"missing_book"})


class MarketReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_starts_with_snapshot_and_seals_previous_capture(self):
        snapshot = {"type": "snapshot", "product_id": "BTC-USD",
                    "bids": [["99", "1"]], "asks": [["100", "2"]]}
        update = {"type": "l2update", "product_id": "BTC-USD",
                  "changes": [["sell", "100", "0.5"]]}

        class Socket:
            def __init__(self, messages):
                self.messages = iter(messages)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def send(self, _):
                pass

            async def recv(self):
                value = next(self.messages, None)
                if value is None:
                    raise ConnectionResetError()
                return json.dumps(value)

        with TemporaryDirectory() as directory, patch("builtins.print"):
            path = Path(directory)
            first = await capture_session("coinbase", path, 5, lambda *_, **__: Socket([snapshot]))
            second = await capture_session("coinbase", path, 5, lambda *_, **__: Socket([update]))
            self.assertEqual(first, ("ConnectionResetError", 2))
            self.assertEqual(second, ("ValueError", 0))
            self.assertEqual(len(list(path.glob("*.book.csv.gz"))), 1)
            self.assertFalse(list(path.glob("*.part")))
