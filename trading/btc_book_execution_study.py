"""Read-only execution-cost grid and passive trade-print study."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from datetime import datetime
from decimal import Decimal
import gzip
import json
from pathlib import Path
import sqlite3
from statistics import mean

from .btc_forward_execution_audit import audit, describe, measure
from .depth_replay import POLICY, VENUES
from .forward_paper_dip import ARRIVAL_OFFSET, END, FIRST_SIGNAL, HOUR, LAG, START, SUBMIT_OFFSET, endpoint
from .live_paper_score import MINUTE, SECOND, _ARCHIVE, market_inputs


WAIT = 24 * HOUR
LIMIT_VOL_MULTIPLIER = 0.5
PRICE_THROUGH = Decimal("0.0005")


def grid(directory, start, end, step):
    slots = range(start, end, step)
    times = {slot * SECOND + offset for slot in slots for offset in (SUBMIT_OFFSET, ARRIVAL_OFFSET)}
    books, _ = market_inputs(directory, times, (), depth=10)
    rows = []
    for slot in slots:
        for venue in VENUES:
            for side in ("buy", "sell"):
                evidence = endpoint(books, venue, slot, side)
                row = {"venue": venue, "side": side, "slot": slot, "state": evidence["state"]}
                if row["state"] == "filled":
                    row.update(measure(side, evidence, venue))
                rows.append(row)
    return rows


def print_touches(directory, slots):
    """Find price touches by receipt time, with coverage checked independently."""
    results = {venue: {slot: {} for slot in slots} for venue in VENUES}
    ordered = sorted(slots)
    end = ordered[-1] + WAIT * SECOND
    for path in sorted(directory.glob("*.trades.csv.gz")):
        match = _ARCHIVE.fullmatch(path.name.replace(".trades.", ".book."))
        if not match or int(match[2]) >= end or int(match[2]) + 3601 * SECOND < ordered[0]:
            continue
        venue = match[1]
        try:
            with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    at = int(row["local_timestamp"])
                    first = bisect_right(ordered, at - WAIT * SECOND)
                    last = bisect_right(ordered, at)
                    if first == last:
                        continue
                    if row["exchange"] != venue:
                        raise ValueError("Unexpected venue in trade capture")
                    price = Decimal(row["price"])
                    if not price.is_finite() or price <= 0:
                        raise ValueError("Invalid trade price")
                    for slot in ordered[first:last]:
                        limit = slots[slot]
                        found = results[venue][slot]
                        for key, level in (("touch", limit), ("through", limit * (1 - PRICE_THROUGH))):
                            if price <= level and (key not in found or at < found[key]):
                                found[key] = at
        except FileNotFoundError:
            continue
    return results


def december_candles(path):
    candles = {}
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            at = int(row["bucket_start_seconds"])
            close = Decimal(row["close"])
            if not START <= at < END or at % HOUR or at in candles or not close.is_finite() or close <= 0:
                raise ValueError("Require unique valid December 2026 hourly candles")
            candles[at] = (None, close)
    return candles


def passive(directory, candles, start, end):
    slots = {}
    for at in sorted(candles):
        submit = at + LAG
        if not (max(start, FIRST_SIGNAL) <= at and submit < END and submit + WAIT + 6 * HOUR < end):
            continue
        last = at - HOUR
        first = last - 168 * HOUR
        if any(t not in candles for t in range(first, last + HOUR, HOUR)):
            continue
        close = candles[last][1]
        if not candles[first][1] < close < candles[last - WAIT][1]:
            continue
        closes = [float(candles[t][1]) for t in range(last - WAIT, last + HOUR, HOUR)]
        volatility = sum((right / left - 1)**2 for left, right in zip(closes, closes[1:]))**0.5
        limit = close * Decimal(str(1 - LIMIT_VOL_MULTIPLIER * volatility))
        if limit > 0:
            slots[submit * SECOND] = limit
    if not slots:
        return []
    touches = print_touches(directory, slots)
    # The trade-coverage loader records empty but complete minutes as zero volume.
    minutes = {at + MINUTE - 1 for slot in slots for at in range(slot, slot + WAIT * SECOND, MINUTE)}
    probes = minutes | {slot + SUBMIT_OFFSET for slot in slots}
    for venue in VENUES:
        for found in touches[venue].values():
            if "through" in found:
                probes.update(found["through"] + h * HOUR * SECOND for h in (1, 6))
    books, coverage = market_inputs(directory, probes, minutes, depth=1)
    rows = []
    for venue in VENUES:
        for slot, limit in slots.items():
            row = {"venue": venue, "submit_us": slot, "limit_usd": str(limit)}
            if any((venue, at + MINUTE - 1) not in coverage for at in range(slot, slot + WAIT * SECOND, MINUTE)):
                row["state"] = "missing_trade_coverage"
            else:
                book = fresh(books[venue].get(slot + SUBMIT_OFFSET), slot + SUBMIT_OFFSET)
                if book is None:
                    row["state"] = "missing_submission_book"
                elif book.asks[0][0] <= limit:
                    row["state"] = "marketable_on_submission"
                else:
                    found = touches[venue][slot]
                    row.update(state="resting", touch_us=found.get("touch"), through_us=found.get("through"))
                    if "through" in found:
                        for hours in (1, 6):
                            at = found["through"] + hours * HOUR * SECOND
                            book = fresh(books[venue].get(at), at)
                            if book is not None:
                                midpoint = (book.bids[0][0] + book.asks[0][0]) / 2
                                row[f"drift_{hours}h_bps"] = float((midpoint / limit - 1) * 10_000)
            rows.append(row)
    return rows


def reconcile(directory, ledger_path, start, end):
    with sqlite3.connect(ledger_path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        logged = audit(db)["attempts"]
    selected = [row for row in logged if start <= row["slot"] < end]
    if not selected:
        return {"counts": {}, "compared_attempts": 0}
    times = {r["slot"] * SECOND + offset for r in selected for offset in (SUBMIT_OFFSET, ARRIVAL_OFFSET)}
    books, _ = market_inputs(directory, times, (), depth=10)
    counts = Counter()
    for row in selected:
        evidence = endpoint(books, row["venue"], row["slot"], row["side"])
        if evidence["state"] == "missing_book":
            counts["archive_book_missing"] += 1
        elif evidence["state"] != row["state"]:
            counts["state_changed"] += 1
        elif evidence["state"] == "filled":
            recreated = measure(row["side"], evidence, row["venue"])
            equal = all(abs(value - row[key]) < 1e-9 for key, value in recreated.items())
            counts["fill_cost_matches" if equal else "fill_cost_changed"] += 1
        else:
            counts["nonfill_state_matches"] += 1
    return {"counts": dict(counts), "compared_attempts": len(selected)}


def distribution(values):
    stats = describe(values)
    if values:
        stats["mean"] = mean(values)
    return stats


def passive_summary(rows):
    output = {}
    for venue in VENUES:
        observations = [r for r in rows if r["venue"] == venue]
        resting = [r for r in observations if r["state"] == "resting"]
        touches = sum(r["touch_us"] is not None for r in resting)
        through = sum(r["through_us"] is not None for r in resting)
        output[venue] = {
            "counts": dict(Counter(r["state"] for r in observations)),
            "base_trade_throughs": through,
            "base_trade_through_rate_ceiling": through / len(resting) if resting else None,
            "upper_bound_touches": touches,
            "upper_bound_touch_rate_ceiling": touches / len(resting) if resting else None,
            "drift_1h_bps": distribution([r["drift_1h_bps"] for r in resting if "drift_1h_bps" in r]),
            "drift_6h_bps": distribution([r["drift_6h_bps"] for r in resting if "drift_6h_bps" in r]),
        }
    return output


def fresh(book, at):
    return book if book is not None and 0 <= at - book.received_us <= POLICY.max_quote_age_us else None


def utc(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None or dt.microsecond:
        raise argparse.ArgumentTypeError("Use an ISO timestamp with a UTC offset and whole seconds")
    return int(dt.timestamp())


def grid_summary(rows):
    groups = {}
    for venue in VENUES:
        for side in ("buy", "sell"):
            selected = [r for r in rows if (r["venue"], r["side"]) == (venue, side)]
            groups[f"{venue}_{side}"] = {
                "counts": dict(Counter(r["state"] for r in selected)),
                "all_in_bps": distribution([r["all_in_bps"] for r in selected if r["state"] == "filled"]),
            }
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--start", required=True, type=utc)
    parser.add_argument("--end", required=True, type=utc)
    parser.add_argument("--step-seconds", type=int, default=300)
    parser.add_argument("--ledger", type=Path, help="Optional forward-trial ledger to reconcile")
    parser.add_argument("--candles", type=Path, help="December 2026 Coinbase hourly CSV including the trial warm-up")
    args = parser.parse_args()
    if not args.captures.is_dir() or args.start >= args.end or args.step_seconds < 1:
        parser.error("Require a capture directory, increasing times and a positive grid step")
    rows = grid(args.captures, args.start, args.end, args.step_seconds)
    result = {"grid_summary": grid_summary(rows), "grid": rows}
    if args.candles:
        result["passive"] = passive(args.captures, december_candles(args.candles), args.start, args.end)
        result["passive_summary"] = passive_summary(result["passive"])
    if args.ledger:
        result["reconciliation"] = reconcile(args.captures, args.ledger, args.start, args.end)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
