"""Build a causal one-second BTC/USD quote sample and a coverage report."""
import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median, quantiles
from zoneinfo import ZoneInfo


SECONDS_PER_DAY = 86_400
ZONES = ("UTC", "Europe/London", "America/New_York", "Asia/Tokyo")
NAME = re.compile(r"(coinbase|kraken)-(\d{4}-\d{2}-\d{2})\.csv\.gz")
SOURCE_COLUMNS = {"exchange", "symbol", "timestamp", "local_timestamp", "ask_amount",
                  "ask_price", "bid_price", "bid_amount"}
DATA_COLUMNS = (
    "venue", "instrument", "bucket_start_us", "available_at_us", "source_received_at_us",
    "exchange_time_us", "bid", "ask", "bid_size_btc", "ask_size_btc", "split",
)


def read_day(path, venue, start_second):
    """Select the last received book update per UTC second, preserving ties."""
    end_second = start_second + SECONDS_PER_DAY
    latest = {}
    total = invalid = outside = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        header = next(rows, [])
        if set(header) != SOURCE_COLUMNS or len(header) != len(SOURCE_COLUMNS):
            raise ValueError(f"Unexpected quote columns in {path.name}")
        indexes = [header.index(name) for name in (
            "exchange", "symbol", "timestamp", "local_timestamp",
            "bid_price", "ask_price", "bid_amount", "ask_amount",
        )]
        for row in rows:
            total += 1
            source, symbol, exchange_time, received_time, bid, ask, bid_size, ask_size = (
                row[index] for index in indexes
            )
            if source != venue or symbol.upper().replace("-", "/") not in ("BTC/USD", "XBT/USD"):
                raise ValueError(f"Unexpected venue or instrument in {path.name}")
            received = int(received_time)
            second = received // 1_000_000
            if not start_second <= second < end_second:
                outside += 1
                continue
            try:
                bid_value = float(bid)
                ask_value = float(ask)
                valid = isfinite(bid_value) and isfinite(ask_value) and 0 < bid_value <= ask_value
            except ValueError:
                valid = False
            invalid += not valid
            former = latest.get(second)
            if former is None or received >= former[0]:
                latest[second] = (received, exchange_time, bid, ask, bid_size, ask_size,
                                  bid_value if valid else None, ask_value if valid else None)
    return latest, {"source_rows": total, "invalid_price_rows": invalid, "outside_utc_date_rows": outside}


def hour_labels(start_second):
    hours = {}
    for hour in range(24):
        utc = datetime.fromtimestamp(start_second + hour * 3600, timezone.utc)
        hours[hour] = [
            (zone, "weekend" if local.weekday() >= 5 else "weekday", local.hour)
            for zone in ZONES for local in (utc.astimezone(ZoneInfo(zone)),)
        ]
    return hours


def metrics(actual, expected, spreads, moves):
    def stats(values):
        return {
            "median": median(values),
            "p90": quantiles(values, n=10, method="inclusive")[-1] if len(values) > 1 else values[0],
        } if values else {"median": None, "p90": None}

    spread_stats, move_stats = stats(spreads), stats(moves)
    return {
        "quote_seconds": actual, "requested_seconds": expected,
        "quote_update_coverage": actual / expected if expected else None,
        "median_spread_bps": spread_stats["median"], "p90_spread_bps": spread_stats["p90"],
        "minute_moves": len(moves), "median_abs_1m_move_bps": move_stats["median"],
        "p90_abs_1m_move_bps": move_stats["p90"],
        "spread_bps_under_1": sum(s < 1 for s in spreads),
        "spread_bps_1_to_under_5": sum(1 <= s < 5 for s in spreads),
        "spread_bps_5_or_more": sum(s >= 5 for s in spreads),
        "abs_1m_move_bps_under_5": sum(m < 5 for m in moves),
        "abs_1m_move_bps_5_to_under_20": sum(5 <= m < 20 for m in moves),
        "abs_1m_move_bps_20_or_more": sum(m >= 20 for m in moves),
    }


def build_archive(files, dataset, holdout_from):
    daily = []
    expected = defaultdict(int)
    spreads = defaultdict(list)
    moves = defaultdict(list)
    writer = csv.writer(dataset, lineterminator="\n")
    writer.writerow(DATA_COLUMNS)
    for path in sorted(files):
        match = NAME.fullmatch(path.name)
        if not match:
            raise ValueError(f"Expected venue-YYYY-MM-DD.csv.gz, got {path.name}")
        venue, day = match.groups()
        session = date.fromisoformat(day)
        start = int(datetime(session.year, session.month, session.day, tzinfo=timezone.utc).timestamp())
        split = "held_out" if session >= holdout_from else "training"
        latest, counts = read_day(path, venue, start)
        if not counts["source_rows"]:
            raise ValueError(f"Empty quote file: {path.name}")
        labels = hour_labels(start)
        for keys in labels.values():
            for key in keys:
                expected[(venue, *key)] += 3600
        daily_spreads, daily_moves = [], []
        minute_closes = {}
        for second in sorted(latest):
            received, exchange_time, bid, ask, bid_size, ask_size, bid_value, ask_value = latest[second]
            if bid_value is None:
                continue
            writer.writerow((venue, "BTC/USD", second * 1_000_000, (second + 1) * 1_000_000,
                             received, exchange_time, bid, ask, bid_size, ask_size, split))
            midpoint = (bid_value + ask_value) / 2
            spread = (ask_value - bid_value) / midpoint * 10_000
            daily_spreads.append(spread)
            keys = labels[(second - start) // 3600]
            for key in keys:
                spreads[(venue, *key)].append(spread)
            if second % 60 >= 55:
                minute_closes[second // 60] = midpoint
        for minute, midpoint in minute_closes.items():
            previous = minute_closes.get(minute - 1)
            if previous is None:
                continue
            move = abs(midpoint / previous - 1) * 10_000
            daily_moves.append(move)
            for key in labels[(minute * 60 - start) // 3600]:
                moves[(venue, *key)].append(move)
        with path.open("rb") as raw:
            digest = hashlib.file_digest(raw, "sha256").hexdigest()
        daily.append({"venue": venue, "utc_date": day, "split": split, "source_sha256": digest, **counts,
                      **metrics(len(daily_spreads), SECONDS_PER_DAY, daily_spreads, daily_moves)})
    hours = [{"venue": venue, "zone": zone, "day_type": day_type, "local_hour": hour,
              **metrics(len(spreads[key]), count, spreads[key], moves[key])}
             for key, count in sorted(expected.items()) for venue, zone, day_type, hour in (key,)]
    return {"days": daily, "by_local_hour": hours}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_directory", type=Path)
    parser.add_argument("dataset", type=Path, help="New quote CSV path")
    parser.add_argument("report", type=Path, help="New coverage report JSON path")
    parser.add_argument("--holdout-from", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    files = list(args.input_directory.glob("*.csv.gz"))
    if not files:
        parser.error("No quote files found")
    try:
        with args.dataset.open("x", encoding="utf-8", newline="") as dataset:
            summary = build_archive(files, dataset, args.holdout_from)
        with args.report.open("x", encoding="utf-8") as report:
            json.dump(summary, report, indent=2)
            report.write("\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
