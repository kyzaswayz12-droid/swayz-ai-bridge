"""Audit the frozen BTC paper trial against raw market receipt timestamps."""
from bisect import bisect_right
from collections import Counter
import csv
import gzip
import json
from math import ceil, sqrt
from statistics import median, mean

from .btc_forward_execution_audit import measure
from .depth_replay import VENUES
from .live_paper_score import _ARCHIVE, market_inputs

SECOND = 1_000_000
WINDOW = 600
FEEDS = {"book": (30, 2), "trades": (120, 120)}


def feed_check(timestamps, start, event, end, feed):
    receipts = sorted(set(t for t in timestamps if start <= t <= end))
    points = [start, *receipts, end]
    gap = max(b - a for a, b in zip(points, points[1:])) / SECOND
    previous = bisect_right(receipts, event)
    age = (event - receipts[previous - 1]) / SECOND if previous else None
    gap_limit, age_limit = FEEDS[feed]
    return {"receipts": len(receipts), "longest_gap_seconds": gap, "age_seconds": age,
            "complete": age is not None and age <= age_limit and gap <= gap_limit}


def receipts(directory, start, end):
    found = {(venue, feed): set() for venue in VENUES for feed in FEEDS}
    for path in directory.glob("*.csv.gz"):
        feed = "trades" if path.name.endswith(".trades.csv.gz") else "book"
        match = _ARCHIVE.fullmatch(path.name.replace(".trades.", ".book."))
        if not match or int(match[2]) > end or int(match[2]) + 3601 * SECOND < start:
            continue
        times = set()
        try:
            with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
                for row in csv.DictReader(stream):
                    at = int(row["local_timestamp"])
                    if start <= at <= end and row["exchange"] == match[1]:
                        times.add(at)
        except (OSError, EOFError, ValueError, KeyError):
            continue  # A broken segment supplies no coverage.
        found[match[1], feed].update(times)
    return found


def context(directory, at, trades):
    probes = list(range(at - WINDOW * SECOND, at + WINDOW * SECOND + 1, 60 * SECOND))
    books, _ = market_inputs(directory, probes, (), depth=10)
    spreads = []
    changes = []
    quality = {}
    for venue in VENUES:
        previous = None
        prior_book = None
        same_since = None
        flags = Counter()
        prints = sorted(trades[venue, "trades"])
        for t in probes:
            book = books[venue].get(t)
            if book is None or not 0 <= t - book.received_us <= 2 * SECOND:
                previous = prior_book = same_since = None
                continue
            bid, ask = book.bids[0][0], book.asks[0][0]
            if bid >= ask:
                flags["locked_or_crossed_minute_books"] += 1
                previous = prior_book = same_since = None
                continue
            levels = book.bids, book.asks
            if levels != prior_book:
                same_since = t
            elif t - same_since >= 120 * SECOND:
                flags["repeated_depth_minute_books"] += 1
                if bisect_right(prints, t) > bisect_right(prints, same_since):
                    flags["repeated_depth_with_new_trades"] += 1
            prior_book = levels
            mid = (bid + ask) / 2
            spreads.append(float((ask - bid) / mid * 10_000))
            if previous is not None:
                changes.append(float((mid / previous - 1) * 10_000))
            previous = mid
        quality[venue] = dict(flags)
    return {"book_quality": quality, "spread_bps": median(spreads) if spreads else None,
            "volatility_bps": sqrt(sum(m ** 2 for m in changes)) if changes else None,
            "spread_quotes": len(spreads), "volatility_moves": len(changes)}


def coverage(directory, seconds, *, trailing=False, include_context=False):
    event = seconds * SECOND
    start = event - WINDOW * SECOND
    end = event if trailing else event + WINDOW * SECOND
    raw = receipts(directory, start, end)
    feeds = {f"{venue}_{feed}": feed_check(times, start, event, end, feed)
             for (venue, feed), times in raw.items()}
    state = {"feeds": feeds, "complete": all(f["complete"] for f in feeds.values())}
    if include_context:
        try:
            state.update(context(directory, event, raw))
        except (OSError, EOFError, ValueError, KeyError):
            state.update(spread_bps=None, volatility_bps=None, book_quality=None)
    return state


def refresh(db, captures, archive, now, copy_times, previous):
    result = dict(previous)
    signals = list(db.execute("SELECT at FROM decisions WHERE state='signal'"))
    for (at,) in signals:
        key = f"signal/{at}"
        if key in result or at + 7 * 60 > now:
            continue
        state = coverage(captures, at, trailing=True)
        i = bisect_right(copy_times, at)
        age = at - copy_times[i - 1] if i else None
        result[key] = {**state, "event": "signal", "at": at,
                       "copy_age_seconds": age,
                       "complete": state["complete"] and age is not None and age < 600}
    observations = {}
    positions = db.execute("SELECT venue,decision,entry_at,original_exit,state FROM positions").fetchall()
    actual = {(venue, decision, side, slot): json.loads(raw)
              for venue, decision, side, slot, raw in db.execute("SELECT venue,decision,side,slot,evidence FROM attempts")}
    round_trips = Counter()
    for venue, decision, entry, finish, position in positions:
        primary = [("buy", entry)]
        if position in ("open", "closed"):
            primary.append(("sell", finish))
        keys = []
        appendices = [(side, slot) for v, d, side, slot in actual if (v, d) == (venue, decision)
                      and (side, slot) not in primary]
        for side, at in [*primary, *appendices]:
            key = f"{venue}/{decision}/{side}/{at}"
            if (side, at) in primary:
                keys.append(key)
            if key in result or at + 22 * 60 > now:
                continue
            if at not in observations:
                observations[at] = coverage(archive, at, include_context=True)
            state = observations[at]
            evidence = actual.get((venue, decision, side, at))
            costs = measure(side, evidence, venue) if evidence and evidence["state"] == "filled" else {}
            result[key] = {**state, **costs, "event": side, "at": at,
                           "venue": venue, "primary": (side, at) in primary,
                           "paper_state": evidence["state"] if evidence else "no_attempt",
                           "complete": state["complete"] and evidence is not None
                                       and evidence["state"] == "filled"}
        if position == "closed":
            if any(k not in result for k in keys):
                round_trips["awaiting_coverage"] += 1
            elif len(keys) == 2 and all(result[k]["complete"] for k in keys):
                round_trips["auditable"] += 1
            else:
                round_trips["unauditable"] += 1
        else:
            round_trips[position] += 1
    return result, dict(round_trips)


def coverage_summary(rows):
    primary = [r for r in rows if r.get("primary") and r["event"] in ("buy", "sell")]
    output = {}
    for complete in (True, False):
        selected = [r for r in primary if r["complete"] == complete]
        metrics = {}
        for key in ("spread_bps", "volatility_bps"):
            values = [r[key] for r in selected if r[key] is not None]
            metrics[key] = {"count": len(values), "median": median(values) if values else None}
        output["auditable" if complete else "unauditable"] = {"count": len(selected), **metrics}
    costs = [r["all_in_bps"] for r in primary if r["complete"]]
    bucket = ceil(max(costs) / 5) * 5 if costs else None
    output["observed_mean_cost_bps"] = mean(costs) if costs else None
    output["missing_cost_stress_bucket_bps"] = bucket
    output["stressed_mean_cost_bps"] = (sum(costs) + (len(primary) - len(costs)) * bucket) / len(primary) if bucket is not None else None
    output["signal_coverage"] = dict(Counter("auditable" if r["complete"] else "unauditable"
                                              for r in rows if r["event"] == "signal"))
    return output


def seed_check(directory, start, end):
    if end - start < 10.5 * 3600:
        raise ValueError("The challenge needs 10.5 hours of capture")
    samples = range(start * SECOND, end * SECOND, 60 * SECOND)
    books, _ = market_inputs(directory, samples, ())
    buckets = {}
    for venue in VENUES:
        previous = None
        for t in samples:
            book = books[venue].get(t)
            if not book or not 0 <= t - book.received_us <= 2 * SECOND:
                previous = None
                continue
            mid = (book.bids[0][0] + book.asks[0][0]) / 2
            if previous is not None:
                hour = t // (3600 * SECOND) * 3600
                count, squares = buckets.get(hour, (0, 0.0))
                buckets[hour] = count + 1, squares + float(mid / previous - 1) ** 2
            previous = mid
    eligible = {h: s for h, (n, s) in buckets.items() if n >= 40 and start <= h and h + 3600 <= end}
    if not eligible:
        raise ValueError("No full hour with enough fresh one-minute book observations")
    volatile_hour = max(eligible, key=eligible.get)
    checks = []
    for seed, radius_seconds in ((start + 1800, 150), ((start + end) // 2, 150), (volatile_hour + 1800, 1800)):
        at = seed * SECOND
        left, right = at - WINDOW * SECOND, at + WINDOW * SECOND
        observed = receipts(directory, left, right)
        radius = radius_seconds * SECOND
        for venue in VENUES:
            for feed in FEEDS:
                times = observed[venue, feed]
                kept = {t for t in times if not at - radius <= t < at + radius}
                before = feed_check(times, left, at, right, feed)
                after = feed_check(kept, left, at, right, feed)
                checks.append({"at": seed, "venue": venue, "feed": feed,
                               "baseline_complete": before["complete"], "flagged": not after["complete"],
                               "deleted_receipts": len(times) - len(kept)})
    return {"most_volatile_hour": volatile_hour, "checks": checks,
            "newly_flagged": sum(r["baseline_complete"] and r["flagged"] for r in checks),
            "all_seeded_windows_flagged": all(r["flagged"] for r in checks)}


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    from .btc_book_execution_study import utc

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--start", required=True, type=utc)
    parser.add_argument("--end", required=True, type=utc)
    args = parser.parse_args()
    challenge = seed_check(args.captures, args.start, args.end)
    print(json.dumps(challenge, indent=2))
    if not challenge["all_seeded_windows_flagged"]:
        raise SystemExit(1)
