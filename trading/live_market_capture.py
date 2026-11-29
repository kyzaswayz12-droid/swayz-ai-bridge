"""Capture public BTC/USD order books and trades into offline replay archives."""
import argparse
import asyncio
import csv
from datetime import datetime, timezone
from contextlib import ExitStack, nullcontext
from decimal import Decimal
import gzip
import json
from pathlib import Path
import signal
from time import time_ns
from uuid import uuid4
from zlib import crc32

from .capture_storage import CaptureStorage
from .depth_replay import VENUES, eligibility, sample_books, sweep

URLS = {"coinbase": "wss://ws-feed.exchange.coinbase.com", "kraken": "wss://ws.kraken.com/v2"}
BOOK_FIELDS = ("exchange", "symbol", "timestamp", "local_timestamp", "is_snapshot", "side", "price", "amount")
TRADE_FIELDS = ("exchange", "symbol", "timestamp", "local_timestamp", "trade_id", "price", "amount", "aggressor_side")
DEPTH = 10
IDLE_SECONDS = 15


def subscriptions(venue):
    if venue == "coinbase":
        return [{"type": "subscribe", "product_ids": ["BTC-USD"],
                 "channels": ["level2_batch", "matches", "heartbeat"]}]
    return [{"method": "subscribe", "params": {"channel": "book", "symbol": ["BTC/USD"], "depth": DEPTH}},
            {"method": "subscribe", "params": {"channel": "trade", "symbol": ["BTC/USD"], "snapshot": False}}]


def exchange_time(value, received):
    if value is None:
        return received
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Exchange timestamp requires a UTC offset")
    return int(stamp.timestamp()) * 1_000_000 + stamp.microsecond


def level(price, amount):
    price, amount = Decimal(price), Decimal(amount)
    if not price.is_finite() or price <= 0 or not amount.is_finite() or amount < 0:
        raise ValueError("Invalid price or size")
    return price, amount


def kraken_checksum(book):
    values = []
    for side in ("ask", "bid"):
        for price in sorted(book[side], reverse=side == "bid")[:DEPTH]:
            values.extend((price, book[side][price]))
    payload = "".join(format(value, "f").replace(".", "").lstrip("0") for value in values)
    return crc32(payload.encode("ascii"))


class Feed:
    def __init__(self, venue):
        self.venue = venue
        self.symbol = VENUES[venue]
        self.ready = False
        self.book = {"bid": {}, "ask": {}}

    def book_rows(self, snapshot, changes, timestamp, received):
        if not snapshot and not self.ready:
            raise ValueError("Book update arrived before snapshot")
        if snapshot and not {"bid", "ask"}.issubset({side for side, _, amount in changes if amount}):
            raise ValueError("Incomplete order book snapshot")
        self.ready = True
        return [(self.venue, self.symbol, timestamp, received, str(snapshot).lower(), side, price, size)
                for side, price, size in changes]

    def trade(self, trade, timestamp, received, amount_key):
        price, amount = level(trade["price"], trade[amount_key])
        if not amount:
            raise ValueError("Trade has zero size")
        side = trade.get("side", "")
        if side not in ("buy", "sell", ""):
            raise ValueError("Unexpected trade side")
        if self.venue == "coinbase" and side:
            # Coinbase matches identify the maker; Kraken v2 reports the taker.
            side = "sell" if side == "buy" else "buy"
        return self.venue, self.symbol, timestamp, received, trade["trade_id"], price, amount, side

    def receive(self, message, received):
        kind = message.get("type")
        if kind == "error" or message.get("success") is False:
            raise ValueError("Exchange rejected market data subscription")
        if self.venue == "coinbase":
            if message.get("product_id") != self.symbol:
                return [], []
            timestamp = exchange_time(message.get("time"), received)
            if kind == "match":
                return [], [self.trade(message, timestamp, received, "size")]
            if kind == "snapshot":
                raw = [(side, price, amount) for side in ("bid", "ask")
                       for price, amount in message[side + "s"]]
            elif kind == "l2update":
                raw = [({"buy": "bid", "sell": "ask"}[side], price, amount)
                       for side, price, amount in message["changes"]]
            else:
                return [], []
            changes = [(side, *level(price, amount)) for side, price, amount in raw]
            snapshot = kind == "snapshot"
            rows = self.book_rows(snapshot, changes, timestamp, received)
            if snapshot:
                self.book = {"bid": {}, "ask": {}}
            for side, price, amount in changes:
                if amount:
                    self.book[side][price] = amount
                else:
                    self.book[side].pop(price, None)
            return rows, []

        data = message.get("data", [])
        if message.get("channel") == "trade" and kind == "update":
            return [], [self.trade(row, exchange_time(row.get("timestamp"), received), received, "qty")
                        for row in data if row.get("symbol") == "BTC/USD"]
        if message.get("channel") != "book" or kind not in ("snapshot", "update"):
            return [], []
        if len(data) != 1 or data[0].get("symbol") != "BTC/USD":
            raise ValueError("Unexpected Kraken book symbol")
        event = data[0]
        timestamp = exchange_time(event.get("timestamp"), received)
        snapshot = kind == "snapshot"
        if not snapshot and not self.ready:
            raise ValueError("Kraken update arrived before snapshot")
        book = {}
        changes = []
        for side in ("bid", "ask"):
            before = self.book[side]
            updated = {} if snapshot else before.copy()
            for entry in event.get(side + "s", []):
                price, amount = level(entry["price"], entry["qty"])
                if amount:
                    # Preserve wire precision even when a numerically identical price is updated.
                    updated.pop(price, None)
                    updated[price] = amount
                else:
                    updated.pop(price, None)
            prices = sorted(updated, reverse=side == "bid")[:DEPTH]
            book[side] = {price: updated[price] for price in prices}
            if not snapshot:
                changes.extend((side, price, Decimal(0)) for price in sorted(before.keys() - book[side].keys()))
            changes.extend((side, price, updated[price]) for price in prices
                           if snapshot or before.get(price) != updated[price])
        if type(event.get("checksum")) is not int or kraken_checksum(book) != event["checksum"]:
            raise ValueError("Kraken book checksum mismatch")
        rows = self.book_rows(snapshot, changes, timestamp, received)
        self.book = book
        return rows, []


class CaptureSegment:
    def __init__(self, directory, venue, start, connection_id, index, storage):
        self.storage = storage
        self.name = f"{venue}-{start}-{connection_id}-{index}"
        self.paths = [directory / f"{self.name}.{suffix}.csv.gz" for suffix in ("book", "trades")]
        self.partial = [path.with_suffix(".gz.part") for path in self.paths]
        self.counts = [0, 0]
        self.files = ExitStack()
        try:
            writers = []
            for path, fields in zip(self.partial, (BOOK_FIELDS, TRADE_FIELDS)):
                archive = storage.open(path) if storage is not None else gzip.open(
                    path, "xt", encoding="utf-8", newline="",
                )
                writer = csv.writer(self.files.enter_context(archive))
                writer.writerow(fields)
                writers.append(writer)
            self.writers = writers
        except Exception:
            self.close(usable=False)
            raise

    def write(self, book_rows, trade_rows):
        for index, rows in enumerate((book_rows, trade_rows)):
            self.writers[index].writerows(rows)
            self.counts[index] += len(rows)

    def close(self, *, usable=True):
        try:
            self.files.close()
        except Exception:
            usable = False
            raise
        finally:
            finalized = []
            for path, partial in zip(self.paths, self.partial):
                if usable and self.counts[0]:
                    # Even an empty trade stream records coverage during this connection.
                    partial.rename(path)
                    finalized.append(path)
                elif self.storage is not None:
                    self.storage.discard(partial)
                else:
                    partial.unlink(missing_ok=True)
            if self.storage is not None and finalized:
                self.storage.finalize(self.name, finalized)

    def finish(self, venue, reason, usable=True):
        self.close(usable=usable)
        print(json.dumps({"venue": venue, "book_rows": self.counts[0], "trade_rows": self.counts[1],
                          "reason": reason, "session": self.name}), flush=True)


async def capture_session(venue, directory, rotate_seconds, connect, stop=None, storage=None):
    from websockets.exceptions import WebSocketException

    loop = asyncio.get_running_loop()
    feed = Feed(venue)
    connection_id = uuid4().hex
    index = total_book_rows = previous_received = 0
    segment = None
    socket_open = False
    usable = True
    reason = "shutdown"
    try:
        async with connect(URLS[venue], open_timeout=8, max_size=16 * 1024 * 1024) as socket:
            socket_open = True
            for subscription in subscriptions(venue):
                await socket.send(json.dumps(subscription))
            last_book = loop.time()
            rotate_at = last_book + rotate_seconds
            while stop is None or not stop.is_set():
                timeout = last_book + IDLE_SECONDS - loop.time()
                if timeout <= 0:
                    raise TimeoutError("Book feed went idle")
                try:
                    raw = await asyncio.wait_for(socket.recv(), min(timeout, 1))
                except TimeoutError:
                    if loop.time() >= last_book + IDLE_SECONDS:
                        raise
                    continue
                received = max(time_ns() // 1000, previous_received + 1)
                previous_received = received
                book_rows, trade_rows = feed.receive(json.loads(raw, parse_float=Decimal), received)
                if book_rows:
                    last_book = loop.time()
                    if segment is not None and last_book >= rotate_at:
                        finished, segment = segment, None
                        finished.finish(venue, "rotation")
                        index += 1
                        book_rows = feed.book_rows(True, [
                            (side, price, amount) for side, levels in feed.book.items()
                            for price, amount in levels.items()
                        ], book_rows[0][2], received)
                    if segment is None:
                        segment = CaptureSegment(directory, venue, received, connection_id, index, storage)
                        rotate_at = last_book + rotate_seconds
                if segment is not None:
                    segment.write(book_rows, trade_rows)
                    total_book_rows += len(book_rows)
    except TimeoutError:
        reason = "book_feed_timeout"
    except (WebSocketException, ConnectionError, ValueError, ArithmeticError, KeyError, TypeError) as error:
        reason = type(error).__name__
    except OSError as error:
        reason = type(error).__name__
        if socket_open:
            usable = False
            raise
    finally:
        if segment is not None:
            segment.finish(venue, reason, usable=usable)
        else:
            print(json.dumps({"venue": venue, "book_rows": 0, "trade_rows": 0, "reason": reason}), flush=True)
    return reason, total_book_rows


async def collect(directory, seconds, rotate_seconds, storage=None):
    from websockets import connect

    stop = asyncio.Event()

    async def worker(venue):
        delay = 1
        while not stop.is_set():
            reason, rows = await capture_session(venue, directory, rotate_seconds, connect, stop, storage)
            if not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    pass
                delay = 1 if rows else min(delay * 2, 30)

    loop = asyncio.get_running_loop()
    for name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(name, stop.set)
    tasks = [asyncio.create_task(worker(venue)) for venue in URLS]
    timer = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait([timer, *tasks], timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for task in done - {timer}:
            task.result()
    finally:
        stop.set()
        await asyncio.gather(timer, *tasks, return_exceptions=True)
        for name in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(name)


def paper_check(coinbase_path, kraken_path, at):
    probes = [at, at + 250_000]
    books = {}
    for venue, path in (("coinbase", coinbase_path), ("kraken", kraken_path)):
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            rows = csv.DictReader(stream)
            first = next(rows, None)
            last = first
            for row in rows:
                last = row
            if first is None or not int(first["local_timestamp"]) <= at <= probes[1] <= int(last["local_timestamp"]):
                books[venue] = dict.fromkeys(probes)
                continue
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            books[venue] = sample_books(stream, venue, probes)
    result = {}
    for primary, peer in (("coinbase", "kraken"), ("kraken", "coinbase")):
        entry, arrival = probes
        reason = eligibility(books[primary][entry], books[peer][entry], entry)
        reason = reason or eligibility(books[primary][arrival], books[peer][arrival], arrival)
        if reason:
            result[primary] = {"state": "sit_out", "reason": reason}
        else:
            filled, notional, _ = sweep(books[primary][arrival].asks, Decimal("0.001"))
            result[primary] = {"state": "paper_fill", "filled_btc": str(filled),
                               "vwap_usd": str(notional / filled)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--seconds", type=int)
    capture.add_argument("--rotate-seconds", type=int, default=3600)
    capture.add_argument("--max-storage-mib", type=int)
    replay = commands.add_parser("paper-check")
    for venue in URLS:
        replay.add_argument("--" + venue, type=Path, required=True)
    replay.add_argument("--decision-us", type=int, required=True)
    args = parser.parse_args()
    if args.command == "paper-check":
        print(json.dumps(paper_check(args.coinbase, args.kraken, args.decision_us), indent=2))
    else:
        if not 5 <= args.rotate_seconds <= 3600 or (args.seconds is not None and args.seconds < 1):
            parser.error("Rotate interval must be 5–3600 seconds and capture duration must be positive")
        args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        if args.max_storage_mib is not None and args.max_storage_mib < 1:
            parser.error("Capture storage cap must be at least 1 MiB")
        storage = (CaptureStorage(args.output, args.max_storage_mib * 1024 * 1024)
                   if args.max_storage_mib is not None else None)
        with storage.locked() if storage is not None else nullcontext():
            asyncio.run(collect(args.output, args.seconds, args.rotate_seconds, storage))


if __name__ == "__main__":
    main()
