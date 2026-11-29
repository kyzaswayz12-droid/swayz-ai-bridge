"""Replay historical BTC/USD L2 updates and price independent hypothetical orders."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
import gzip
from itertools import groupby
import json
from pathlib import Path

from .execution_checks import D, ExecutionPolicy, SECOND_US
from .pretraining import FINAL_TEST_FROM

POLICY = ExecutionPolicy()
VENUES = {"coinbase": "BTC-USD", "kraken": "XBT-USD"}
SIZES = (D("0.001"), D("0.01"), D("0.05"), D("0.25"), D("1"))
DELAYS = (50_000, 250_000, 1_500_000)


@dataclass(frozen=True)
class Depth:
    received_us: int
    bids: tuple
    asks: tuple

    @property
    def midpoint(self):
        return (self.bids[0][0] + self.asks[0][0]) / 2

    @property
    def spread_bps(self):
        return (self.asks[0][0] - self.bids[0][0]) / self.midpoint * 10_000


def sample_books(stream, venue, probes, depth=10, window=None, require_following_event=False,
                 atomic_snapshots=False, covered_until=None):
    rows = csv.DictReader(stream)
    levels = {"bid": {}, "ask": {}}
    last = None
    snapshot = False
    started = False
    results = {}
    probe = iter(sorted(set(probes)))
    next_probe = next(probe, None)

    def observe():
        if not started or (snapshot and not atomic_snapshots) or not all(levels.values()):
            return None
        bids = tuple(sorted(levels["bid"].items(), reverse=True)[:depth])
        asks = tuple(sorted(levels["ask"].items())[:depth])
        return Depth(last, bids, asks)

    for received, batch in groupby(rows, key=lambda row: int(row["local_timestamp"])):
        if window is not None and not window[0] <= received < window[1]:
            raise ValueError("Depth update is outside the requested UTC hour")
        if last is not None and received < last:
            raise ValueError("Book updates must be in receipt order")
        while next_probe is not None and next_probe < received:
            results[next_probe] = observe()
            next_probe = next(probe, None)
        if next_probe is None:
            break
        for row in batch:
            if row["exchange"] != venue or row["symbol"].replace("/", "-") != VENUES[venue]:
                raise ValueError("Wrong venue or instrument in depth archive")
            is_snapshot = row["is_snapshot"]
            if is_snapshot not in ("true", "false"):
                raise ValueError("Invalid snapshot marker")
            if is_snapshot == "true":
                if not snapshot:
                    for side in levels.values():
                        side.clear()
                snapshot = started = True
            elif not started:
                continue
            else:
                snapshot = False
            price, amount = D(row["price"]), D(row["amount"])
            if not price.is_finite() or price <= 0 or not amount.is_finite() or amount < 0:
                raise ValueError("Invalid price level")
            side = levels[row["side"]]
            if amount:
                side[price] = amount
            else:
                side.pop(price, None)
            last = received
    while next_probe is not None:
        covered = covered_until is not None and next_probe < covered_until
        results[next_probe] = observe() if covered or not require_following_event else None
        next_probe = next(probe, None)
    return results


def eligibility(primary, peer, at):
    if primary is None or peer is None:
        return "missing_book"
    for book in (primary, peer):
        if not 0 <= at - book.received_us <= POLICY.max_quote_age_us:
            return "stale_book"
        if book.bids[0][0] >= book.asks[0][0]:
            return "locked_or_crossed_book"
        if book.spread_bps > POLICY.max_spread_bps:
            return "wide_spread"
    if abs(primary.midpoint - peer.midpoint) / primary.midpoint * 10_000 > POLICY.max_venue_gap_bps:
        return "feeds_disagree"
    return None


def sweep(levels, size):
    remainder = size
    notional = D(0)
    used = 0
    for price, available in levels:
        filled = min(remainder, available)
        remainder -= filled
        notional += price * filled
        used += 1
        if not remainder:
            break
    return size - remainder, notional, used


def replay_day(day, paths, depth):
    if day >= FINAL_TEST_FROM:
        raise ValueError("September and later are reserved")
    start = int(datetime.combine(day, time.min, timezone.utc).timestamp()) * SECOND_US
    # Independent paper orders every 30 seconds in the first UTC hour.
    decisions = [start + second * SECOND_US + 875_000 for second in range(30, 3599, 30)]
    probes = set(decisions) | {at + delay for at in decisions for delay in DELAYS}
    books = {}
    for venue, path in paths.items():
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            books[venue] = sample_books(
                stream, venue, probes, depth, window=(start, start + 3600 * SECOND_US),
            )
    for venue, peer in (("coinbase", "kraken"), ("kraken", "coinbase")):
        for at in decisions:
            initial = books[venue][at]
            reference = books[peer][at]
            decision_reason = eligibility(initial, reference, at)
            features = {
                "decision_bid_usd": initial.bids[0][0] if initial else None,
                "decision_ask_usd": initial.asks[0][0] if initial else None,
                "decision_bid_btc": initial.bids[0][1] if initial else None,
                "decision_ask_btc": initial.asks[0][1] if initial else None,
                "decision_bid_depth_btc": sum(amount for _, amount in initial.bids) if initial else None,
                "decision_ask_depth_btc": sum(amount for _, amount in initial.asks) if initial else None,
                "decision_feed_age_us": at - initial.received_us if initial else None,
                "decision_peer_age_us": at - reference.received_us if reference else None,
                "decision_venue_gap_bps": (abs(initial.midpoint - reference.midpoint) / initial.midpoint * 10_000
                                           if initial and reference else None),
            }
            for side, levels in (("bid", initial.bids if initial else ()), ("ask", initial.asks if initial else ())):
                features[f"decision_{side}_levels"] = json.dumps(
                    [[str(price), str(amount)] for price, amount in levels], separators=(",", ":"),
                )
            for delay in DELAYS:
                arrival = at + delay
                execution = books[venue][arrival]
                reason = decision_reason or eligibility(execution, books[peer][arrival], arrival)
                for side in ("buy", "sell"):
                    levels = () if reason else (execution.asks if side == "buy" else execution.bids)
                    for size in SIZES:
                        filled, notional, used = sweep(levels, size)
                        fee = notional * POLICY.fee_rate
                        best_only = min(size, levels[0][1]) if levels else D(0)
                        price = notional / filled if filled else None
                        cost = (10_000 * ((1 if side == "buy" else -1) * (price / initial.midpoint - 1)
                                          + fee / (initial.midpoint * filled))) if filled else None
                        yield {
                            "date": day.isoformat(), "venue": venue, "decision_us": at, "delay_us": delay,
                            "side": side, "requested_btc": size, **features, "filled_btc": filled,
                            "fill_fraction": filled / size, "best_only_filled_btc": best_only,
                            "levels_used": used, "vwap_usd": price, "fee_usd": fee, "cost_bps_vs_decision_mid": cost,
                            "reason": reason or ("observed_depth_exhausted" if filled < size else "filled"),
                        }


def summarize(rows):
    counts = Counter()
    for row in rows:
        venue = row["venue"]
        counts[(venue, row["reason"])] += 1
        if row["levels_used"] > 1:
            counts[(venue, "used_multiple_levels")] += 1
        if row["filled_btc"] == row["requested_btc"] > row["best_only_filled_btc"]:
            counts[(venue, "full_fills_only_with_depth")] += 1
    summary = {venue: {metric: count for (source, metric), count in sorted(counts.items()) if source == venue}
               for venue in VENUES}
    return {"orders": len(rows), "venues": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--coinbase", type=Path, required=True)
    parser.add_argument("--kraken", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = list(replay_day(args.date, {venue: getattr(args, venue) for venue in VENUES}, depth=10))
    with args.output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summarize(rows), indent=2))


if __name__ == "__main__":
    main()
