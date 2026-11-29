"""Build chronological one-hour BTC/USD paper-trade labels and benchmarks."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from .btc_execution_learner import DECISION_OFFSET, POLICY, SECOND, VENUES, read_snapshots
from .execution_checks import D, paper_fill
from .pretraining import data_split

SIZE = D("0.001")
MOMENTUM_BPS = D("15")
HOUR_SECONDS = 3600
INPUTS = ("venue", "available_at_utc", "midpoint", "spread_bps", "traded_btc_last_minute",
          "return_15m_bps", "realized_volatility_15m_bps", "utc_day_type", "regional_hour_overlap")


def opportunity(primary, peer, at):
    entry = paper_fill(primary, peer, at_us=at, side="buy", quantity=SIZE, policy=POLICY)
    if entry["status"] != "filled":
        return {"status": "entry_unfilled", "reason": entry.get("reason", entry["status"])}
    exit_order = paper_fill(primary, peer, at_us=at + HOUR_SECONDS * SECOND, side="sell",
                            quantity=SIZE, policy=POLICY)
    if exit_order["status"] != "filled":
        return {"status": "exit_unfilled", "reason": exit_order.get("reason", exit_order["status"]),
                "entry_price_usd": str(entry["price"])}
    entry_cost = entry["price"] * SIZE + entry["fee_usd"]
    exit_proceeds = exit_order["price"] * SIZE - exit_order["fee_usd"]
    net = exit_proceeds - entry_cost
    return {"status": "closed", "reason": "", "entry_price_usd": str(entry["price"]),
            "exit_price_usd": str(exit_order["price"]), "fees_usd": str(entry["fee_usd"] + exit_order["fee_usd"]),
            "net_return_bps": str(net / entry_cost * 10_000), "net_usd": str(net),
            "covers_costs": int(net > 0)}


def label_rows(stream, histories):
    seen = set()
    for row in csv.DictReader(stream):
        started = datetime.fromisoformat(row["available_at_utc"])
        split = data_split(started.date())
        if split == "final_test":
            raise ValueError("Final-test data is reserved")
        venue = row["venue"]
        key = venue, started
        if (split != row["split"] or venue not in VENUES or key in seen
                or started.utcoffset() != timezone.utc.utcoffset(None) or started.second or started.microsecond):
            raise ValueError("Invalid or duplicated decision-time UTC minute")
        seen.add(key)
        end = started + timedelta(hours=1)
        sample = {name: row[name] for name in INPUTS}
        sample.update(split=split, planned_exit_utc=end.isoformat(),
                      momentum_enters=int(D(row["return_15m_bps"]) >= MOMENTUM_BPS))
        if end.date() != started.date() or (started.hour == 0 and started.minute == 0):
            # The input consists of separately sampled UTC days. A midnight close can
            # originate in the preceding archive.
            yield {**sample, "status": "outside_sample_day", "reason": "exit_crosses_sample_day"}
            continue
        at = int(started.timestamp()) * SECOND + DECISION_OFFSET
        peer = VENUES[1 - VENUES.index(venue)]
        yield {**sample, **opportunity(histories[split, venue], histories[split, peer], at)}


def benchmark(rows):
    status = Counter(row["status"] for row in rows)
    momentum = [row for row in rows if row["momentum_enters"] and row["status"] != "outside_sample_day"]
    closed = [row for row in momentum if row["status"] == "closed"]
    realized = [D(row["net_return_bps"]) for row in closed]
    return {
        "candidate_minutes": len(rows), "labels_by_status": dict(status),
        "profitable_closed_labels": sum(row.get("covers_costs", 0) for row in rows),
        "momentum": {"threshold_bps": str(MOMENTUM_BPS), "signals": len(momentum), "closed": len(closed),
                     "entry_unfilled": sum(row["status"] == "entry_unfilled" for row in momentum),
                     "unresolved_exits": sum(row["status"] == "exit_unfilled" for row in momentum),
                     "positive_closed_trades": sum(value > 0 for value in realized),
                     "mean_closed_net_bps": float(sum(realized) / len(realized)) if realized else None},
        "sit_out": {"entries": 0, "net_usd": 0},
    }


def build(features, quote_paths, output):
    histories = read_snapshots(quote_paths)
    by_split = defaultdict(list)
    fields = [*INPUTS, "split", "planned_exit_utc", "momentum_enters", "status", "reason", "entry_price_usd",
              "exit_price_usd", "fees_usd", "net_return_bps", "net_usd", "covers_costs"]
    with features.open(encoding="utf-8", newline="") as source:
        rows = list(label_rows(source, histories))
    if not rows:
        raise ValueError("No development rows to label")
    for row in rows:
        by_split[row["split"]].append(row)
    with output.open("x", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return {
        "instrument": "BTC/USD", "direction": "long", "size_btc": str(SIZE), "horizon_seconds": HOUR_SECONDS,
        "assumed_fee_rate_per_side": str(POLICY.fee_rate), "assumed_latency_us_per_side": POLICY.latency_us,
        "by_split": {split: benchmark(rows) for split, rows in sorted(by_split.items())},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.features, args.quotes, args.output), indent=2))


if __name__ == "__main__":
    main()
