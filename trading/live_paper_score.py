"""Score finalized live BTC/USD captures with the frozen fill-fraction model."""
import argparse
from bisect import bisect_left
from collections import defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal
import gzip
from hashlib import sha256
import json
from math import isfinite, sqrt
from pathlib import Path
import re
import sqlite3
from time import time_ns

from .btc_execution_learner import DECISION_OFFSET, POLICY, SECOND, order_features
from .btc_fill_fraction import FRACTION_FEATURES
from .depth_replay import VENUES, eligibility, sample_books, sweep
from .execution_checks import Book
from .market_learner import AdmissionNetwork

MINUTE = 60 * SECOND
DELAY = 250_000
SIZE = Decimal("0.001")
LOOKBACK_MINUTES = 12
_ARCHIVE = re.compile(
    r"(coinbase|kraken)-([0-9]+)-([0-9a-f]{8}|[0-9a-f]{32})(?:-([0-9]+))?\.book\.csv\.gz"
)


def load_model(path):
    data = path.read_bytes()
    raw = json.loads(data)
    network = AdmissionNetwork(feature_count=len(FRACTION_FEATURES))
    hidden = raw["hidden_weights"]
    outputs = raw["output_weights"]
    if (raw.get("kind") != "btc_usd_best_quote_fill_fraction"
            or tuple(raw.get("features", ())) != FRACTION_FEATURES
            or not hidden or len(outputs) != len(hidden) + 1
            or any(len(row) != len(FRACTION_FEATURES) + 1 for row in hidden)
            or any(not isfinite(value) for row in [*hidden, outputs] for value in row)):
        raise ValueError("Invalid frozen BTC/USD fill-fraction model")
    network.hidden_weights = hidden
    network.output_weights = outputs
    return network, sha256(data).hexdigest()


def trade_path(book):
    return book.with_name(book.name.replace(".book.", ".trades."))


def market_inputs(directory, probes, minutes, *, depth=1):
    books = defaultdict(dict)
    volume = {}
    by_venue = defaultdict(list)
    for path in directory.glob("*.book.csv.gz"):
        match = _ARCHIVE.fullmatch(path.name)
        if match:
            sequence = int(match[4]) if match[4] is not None else None
            by_venue[match[1]].append((int(match[2]), path, match[3], sequence))
    probes = sorted(probes)
    for venue, files in by_venue.items():
        files.sort()
        spans = []
        for index, (start, path, connection, sequence) in enumerate(files):
            next_file = files[index + 1] if index + 1 < len(files) else None
            end = min(start + 3601 * SECOND, next_file[0]) if next_file else start + 3601 * SECOND
            continued = (sequence is not None and next_file is not None and next_file[2] == connection
                         and next_file[3] == sequence + 1 and trade_path(next_file[1]).is_file())
            wanted = probes[bisect_left(probes, start):bisect_left(probes, end)]
            # The tail of a prior connected segment might contribute trades even without a probe.
            if not wanted and not (continued and probes[0] < end and start <= probes[-1]):
                continue
            try:
                with gzip.open(path, "rt", encoding="utf-8", newline="") as source:
                    sampled = sample_books(source, venue, wanted, depth=depth, require_following_event=True,
                                           atomic_snapshots=sequence is not None,
                                           covered_until=end if continued else None)
            except FileNotFoundError:
                continue  # The collector may evict a segment while scoring.
            available = {at: book for at, book in sampled.items() if book is not None}
            books[venue].update(available)
            if not available and not continued:
                continue
            left = start if sequence is not None else min(available)
            right = end - 1 if continued else max(available)
            relevant = {minute for minute in minutes if left <= minute and minute - MINUTE < right}
            if not relevant:
                continue
            session_volume = defaultdict(Decimal)
            try:
                with gzip.open(trade_path(path), "rt", encoding="utf-8", newline="") as source:
                    for row in csv.DictReader(source):
                        at = int(row["local_timestamp"])
                        close = (at // MINUTE + 1) * MINUTE - 1
                        if left <= at <= right and close in relevant:
                            if row["exchange"] != venue:
                                raise ValueError("Unexpected venue in trade capture")
                            amount = Decimal(row["amount"])
                            if not amount.is_finite() or amount <= 0:
                                raise ValueError("Invalid trade size")
                            session_volume[close] += amount
            except FileNotFoundError:
                continue
            if continued or sequence is not None:
                if (spans and spans[-1][1] + 1 == left and spans[-1][2] == connection
                        and spans[-1][3] + 1 == sequence):
                    left, _, _, _, previous = spans.pop()
                    for close, amount in previous.items():
                        session_volume[close] += amount
                spans.append((left, right, connection, sequence, session_volume))
            else:
                spans.append((left, right, None, None, session_volume))
        for left, right, _, _, totals in spans:
            volume.update({(venue, minute): totals[minute] for minute in minutes
                           if left <= minute - MINUTE and minute <= right})
    return books, volume


def best_book(book, available):
    bid, bid_size = book.bids[0]
    ask, ask_size = book.asks[0]
    return Book(available, book.received_us, bid, ask, bid_size, ask_size)


def estimate(network, venue, minute, books, volumes):
    peer = "kraken" if venue == "coinbase" else "coinbase"
    at = minute + DECISION_OFFSET
    arrival = at + DELAY
    # Match the training series' one-second snapshot cadence.
    initial, later = (at // SECOND * SECOND - 1, arrival // SECOND * SECOND - 1)
    primary, reference = books[venue].get(initial), books[peer].get(initial)
    end, end_ref = books[venue].get(later), books[peer].get(later)
    if any(book is None for book in (primary, reference, end, end_ref)):
        return None
    reason = eligibility(primary, reference, at)
    if reason:
        return {"state": "sit_out", "reason": reason}
    closes = [books[venue].get(minute - n * MINUTE - 1) for n in range(15, -1, -1)]
    close_times = [minute - n * MINUTE - 1 for n in range(15, -1, -1)]
    if any(book is None or now - book.received_us > 5 * SECOND
           or book.bids[0][0] >= book.asks[0][0] for book, now in zip(closes, close_times)):
        return {"state": "sit_out", "reason": "missing_market_history"}
    if (venue, minute - 1) not in volumes:
        return {"state": "sit_out", "reason": "missing_trade_coverage"}
    prices = [float(book.midpoint) for book in closes]
    row = {
        "venue": venue,
        "return_15m_bps": (prices[-1] / prices[0] - 1) * 10_000,
        "realized_volatility_15m_bps": sqrt(sum(((b / a - 1) * 10_000) ** 2 for a, b in zip(prices, prices[1:]))),
        "traded_btc_last_minute": str(volumes[venue, minute - 1]),
        "utc_day_type": "weekend" if datetime.fromtimestamp(minute / SECOND, timezone.utc).weekday() >= 5 else "weekday",
    }
    rule = float(sweep(primary.asks, SIZE)[0] / SIZE)
    features = order_features(row, best_book(primary, initial), best_book(reference, initial), at, "buy", SIZE)
    prediction = network.forward((*features, DELAY / SECOND, rule))[2]
    arrival_reason = eligibility(end, end_ref, arrival)
    actual, notional, _ = sweep(() if arrival_reason else end.asks, SIZE)
    return {"state": "scored", "predicted_fraction": prediction, "rule_fraction": rule,
            "paper_fraction": float(actual / SIZE), "paper_filled_btc": str(actual),
            "paper_fee_usd": str(notional * POLICY.fee_rate), "paper_sit_out_reason": arrival_reason}


def score(directory, model_path, database, *, now_us=None):
    network, digest = load_model(model_path)
    now = time_ns() // 1000 if now_us is None else now_us
    end = now // MINUTE * MINUTE
    minutes = range(end - LOOKBACK_MINUTES * MINUTE, end, MINUTE)
    # Capture closed quote minutes plus the next snapshot for the paper arrival.
    volume_closes = {minute - 1 for minute in minutes}
    probes = volume_closes | {minute - MINUTE - 1 for minute in minutes}
    probes |= {minute - n * MINUTE - 1 for minute in minutes for n in range(16)}
    probes |= {minute + SECOND - 1 for minute in minutes}
    books, volumes = market_inputs(directory, probes, volume_closes)
    counts = defaultdict(int)
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE IF NOT EXISTS paper_scores (model TEXT, minute_us INTEGER, venue TEXT, result TEXT, "
                   "PRIMARY KEY (model, minute_us, venue))")
        for minute in minutes:
            for venue in VENUES:
                result = estimate(network, venue, minute, books, volumes)
                if result is None:
                    counts["awaiting_capture"] += 1
                    continue
                cursor = db.execute("INSERT OR IGNORE INTO paper_scores VALUES (?, ?, ?, ?)",
                                    (digest, minute, venue, json.dumps(result, sort_keys=True)))
                if cursor.rowcount:
                    counts[result["state"]] += 1
                else:
                    counts["already_recorded"] += 1
    return {"model_sha256": digest, **counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(score(args.captures, args.model, args.database), sort_keys=True))


if __name__ == "__main__":
    main()
