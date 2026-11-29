"""Measure the raw archive and preserve finalized trial evidence independently."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .btc_book_execution_study import grid, grid_summary
from .btc_event_coverage import coverage_summary, refresh
from .live_paper_score import _ARCHIVE, trade_path

MIB = 1024**2
DAY_US = 86400 * 1_000_000


def inventory(directory):
    for book in directory.glob("*.book.csv.gz"):
        match = _ARCHIVE.fullmatch(book.name)
        if not match:
            continue
        trades = trade_path(book)
        try:
            total = book.stat().st_size + trades.stat().st_size
        except FileNotFoundError:
            continue
        yield match[1], int(match[2]), total, book, trades


def retention(pairs, cap_mib, target_days):
    venues = {}
    for venue in ("coinbase", "kraken"):
        selected = [(at, size) for v, at, size, _, _ in pairs if v == venue]
        if not selected:
            venues[venue] = {"segments": 0}
            continue
        first, last = min(t for t, _ in selected), max(t for t, _ in selected)
        span = (last - first) / DAY_US
        total = sum(size for _, size in selected)
        venues[venue] = {"segments": len(selected), "observed_span_days": span,
                         "compressed_mib": total / MIB,
                         "mib_per_day": total / MIB / span if span else None}
    rates = [v.get("mib_per_day") for v in venues.values()]
    complete = all(v.get("observed_span_days", 0) >= 1 for v in venues.values())
    rate = sum(rates) if complete else None
    days = cap_mib / rate if rate else None
    return {"venues": venues, "cap_mib": cap_mib, "projected_days": days,
            "target_days": target_days, "mib_per_day": rate,
            "projected_mib_for_38_days": rate * 38 if rate else None,
            "meets_target_at_observed_rate": days >= target_days if days else None}


def copy_pair(destination, book, trades):
    with TemporaryDirectory(dir=destination) as scratch:
        stage = Path(scratch)
        # Open both sources first so collector eviction cannot interrupt a successful pair copy.
        with book.open("rb") as left, trades.open("rb") as right:
            for source, name in ((left, book.name), (right, trades.name)):
                with (stage / name).open("xb") as output:
                    shutil.copyfileobj(source, output)
        for path in stage.iterdir():
            os.replace(path, destination / path.name)


def copy_ledger(ledger, destination):
    with TemporaryDirectory(dir=destination) as scratch:
        temp = Path(scratch) / "trial.sqlite3"
        with sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True) as source:
            with sqlite3.connect(temp) as backup:
                source.backup(backup)
        os.replace(temp, destination / "trial.sqlite3")


def preserve(pairs, destination, ledger, minimum_free_mib):
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    captures = destination / "captures"
    captures.mkdir(mode=0o700, exist_ok=True)
    copied = vanished = 0
    for _, _, size, book, trades in sorted(pairs, key=lambda pair: pair[1]):
        if (captures / book.name).is_file() and (captures / trades.name).is_file():
            continue
        if shutil.disk_usage(destination).free - size < minimum_free_mib * MIB:
            raise OSError("Evidence store free-space floor reached. Existing evidence retained.")
        try:
            copy_pair(captures, book, trades)
            copied += 1
        except FileNotFoundError:
            vanished += 1
    if ledger.is_file():
        copy_ledger(ledger, destination)
    return {"copied_pairs": copied, "evicted_before_copy": vanished,
            "free_mib": shutil.disk_usage(destination).free // MIB,
            "utc": datetime.now(timezone.utc).isoformat()}


def write_json(path, value):
    with TemporaryDirectory(dir=path.parent) as scratch:
        staged = Path(scratch) / path.name
        staged.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
        os.replace(staged, path)


def refresh_coverage(destination, now):
    ledger = destination / "trial.sqlite3"
    if not ledger.is_file() or not (destination / "copy-heartbeats").is_file():
        return
    report = destination / "event-coverage.json"
    previous = json.loads(report.read_text())["events"] if report.exists() else {}
    timestamps = [int(line) for line in (destination / "copy-heartbeats").read_text().splitlines() if line]
    captures = destination / "captures"
    with sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True) as db:
        events, trips = refresh(db, captures, captures, int(now.timestamp()), sorted(timestamps), previous)
    write_json(report, {"summary": coverage_summary(events.values()), "round_trips": trips, "events": events})


def checksum_previous_day(destination, now):
    day = now.date() - timedelta(days=1)
    target = destination / f"capture-{day}.sha256"
    if target.exists():
        return
    captures = destination / "captures"
    files = sorted(path for _, at, _, book, trades in inventory(captures)
                   if datetime.fromtimestamp(at / 1_000_000, timezone.utc).date() == day
                   for path in (book, trades))
    if not files:
        return
    with TemporaryDirectory(dir=destination) as scratch:
        staged = Path(scratch) / target.name
        with staged.open("w", encoding="utf-8") as output:
            for path in files:
                with path.open("rb") as source:
                    digest = file_digest(source, "sha256").hexdigest()
                output.write(f"{digest}  captures/{path.name}\n")
        os.replace(staged, target)


def nightly(destination, now):
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = end - timedelta(days=1)
    target = destination / f"grid-{start:%Y-%m-%d}.json"
    if target.exists():
        return
    rows = grid(destination / "captures", int(start.timestamp()), int(end.timestamp()), 300)
    with TemporaryDirectory(dir=destination) as scratch:
        staged = Path(scratch) / target.name
        staged.write_text(json.dumps({"start": start.isoformat(), "end": end.isoformat(),
                                      "summary": grid_summary(rows), "grid": rows}, allow_nan=False))
        os.replace(staged, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--cap-mib", type=int, default=512)
    parser.add_argument("--target-days", type=int, default=7)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--minimum-free-mib", type=int, default=5120)
    parser.add_argument("--ledger", type=Path, default=Path("/var/lib/swayz-forward-dip/trial.sqlite3"))
    args = parser.parse_args()
    if not args.captures.is_dir() or min(args.cap_mib, args.target_days, args.minimum_free_mib) < 1:
        parser.error("Require a capture directory and positive limits")
    pairs = list(inventory(args.captures))
    result = retention(pairs, args.cap_mib, args.target_days)
    if args.destination:
        if args.destination.resolve().is_relative_to(args.captures.resolve()):
            parser.error("Destination must be outside the rolling archive")
        result["preservation"] = preserve(pairs, args.destination, args.ledger, args.minimum_free_mib)
        now = datetime.now(timezone.utc)
        heartbeat_start = args.destination / "copy-watch-started"
        if not heartbeat_start.exists():
            heartbeat_start.write_text(str(int(now.timestamp())), encoding="utf-8")
        fresh_venues = {venue for venue, at, _, _, _ in pairs
                        if 0 <= int(now.timestamp()) - at / 1_000_000 <= 15 * 60}
        if (result["preservation"]["copied_pairs"] and result["preservation"]["evicted_before_copy"] == 0
                and fresh_venues == {"coinbase", "kraken"}):
            with (args.destination / "copy-heartbeats").open("a", encoding="utf-8") as stream:
                stream.write(f"{int(now.timestamp())}\n")
        refresh_coverage(args.destination, now)
        if now.hour != 0 or now.minute >= 15:
            nightly(args.destination, now)
            checksum_previous_day(args.destination, now)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
