"""Read-only economic sensitivity study for PR 87 evidence; never a trading policy."""
import argparse
import json
import math
import time
from contextlib import closing
import sqlite3
from collections import defaultdict
from pathlib import Path

# Hypothetical equal per-side rates in bps, not verified account tiers.
RATE_CASES = (10, 13, 20, 30, 40, 50, 60, 80)


def repriced_net(gross_bps, buy_fee_bps, sell_fee_bps):
    vals = (gross_bps, buy_fee_bps, sell_fee_bps)
    if not all(math.isfinite(x) for x in vals):
        raise ValueError("non-finite input")
    if gross_bps <= -10000 or not all(0 <= x < 10000 for x in vals[1:]):
        raise ValueError("invalid return or fee")
    return 10000 * ((1 + gross_bps / 10000) *
                    (1 - sell_fee_bps / 10000) /
                    (1 + buy_fee_bps / 10000) - 1)


def study(db):
    """Descriptive comparisons only; overlapping rows are not independent."""
    groups = defaultdict(lambda: dict(settled=0, priced=0, excluded=0,
                                      original_net_sum=0., cost_reversed=0,
                                      cases={str(f): dict(net_sum=0., improvement_sum=0.,
                                                          positive=0, recovered=0,
                                                          recovered_cost_reversed=0)
                                             for f in RATE_CASES}))
    rows = db.execute("""SELECT t.sid,t.venue,t.quantity,t.entry,t.due,t.fee,l.detail
        FROM trade_lessons l JOIN trials t USING(seq)
        WHERE l.detail IS NOT NULL ORDER BY t.due,t.seq""")
    for sid, venue, quantity, entry, due, fee, raw in rows:
        detail = json.loads(raw)
        for action in ("enter", "delay"):
            lesson = detail.get(action, {})
            key = (sid, venue, quantity, due-entry, action, fee)
            cell = groups[key]
            cell["settled"] += 1
            a = lesson.get("attribution_bps")
            net = lesson.get("net_bps")
            if (not a or net is None or
                    lesson.get("evidence") != {"entry": "filled", "exit": "filled"}):
                cell["excluded"] += 1
                continue
            gross = net + a["fee_cost"]
            if not all(math.isfinite(x) for x in (gross, net, a["midpoint_move"], fee)):
                raise ValueError("non-finite evidence")
            if abs(repriced_net(gross, fee, fee) - net) > 1e-6:
                raise ValueError("original fee reconciliation failed")
            reversed_cost = a["midpoint_move"] > 0 and net < 0
            cell["priced"] += 1
            cell["original_net_sum"] += net
            cell["cost_reversed"] += int(reversed_cost)
            for f in RATE_CASES:
                new = repriced_net(gross, f, f)
                case = cell["cases"][str(f)]
                case["net_sum"] += new
                case["improvement_sum"] += new-net
                case["positive"] += int(new > 0)
                case["recovered"] += int(net < 0 and new > 0)
                case["recovered_cost_reversed"] += int(reversed_cost and new > 0)
    result = []
    for key, cell in sorted(groups.items()):
        result.append(dict(zip(("scenario", "venue", "quantity", "registered_duration_seconds",
                                "action", "original_per_side_fee_bps"), key), **cell))
    return dict(mode="current_snapshot_descriptive_only", training_eligible=False, groups=result,
                caveats=["Same executable entry and exit prices; fees only change.",
                         "Per-side fee cases are hypothetical and not account entitlements.",
                         "No maker fills, turnover tiers, portfolio P&L or independent samples inferred.",
                         "Lesson finalisation timestamps are unavailable; historical as-of replay and training are prohibited.",
                         "Incomplete or unattributed trades excluded from priced results."])


def reporting_summary(db, observed_at):
    """Compact cumulative descriptive snapshot; never consumed by training."""
    groups = study(db)["groups"]
    immediate = [g for g in groups if g["action"] == "enter"]
    priced = sum(g["priced"] for g in immediate)
    result = dict(state="available" if priced else "no priced evidence",
                  observed_at=observed_at, training_eligible=False,
                  settled=sum(g["settled"] for g in immediate), priced=priced,
                  excluded=sum(g["excluded"] for g in immediate),
                  cost_reversed=sum(g["cost_reversed"] for g in immediate),
                  cases={}, strongest=None)
    for fee in (13, 20, 50):
        cells = [g["cases"][str(fee)] for g in immediate]
        result["cases"][str(fee*2)] = dict(
            mean_net_bps=sum(c["net_sum"] for c in cells)/priced if priced else None,
            recovered=sum(c["recovered_cost_reversed"] for c in cells))
    eligible = [g for g in groups if g["priced"] >= 100]
    if eligible:
        best = max(eligible, key=lambda g:g["cases"]["20"]["net_sum"]/g["priced"])
        result["strongest"] = {k:best[k] for k in ("scenario","venue","quantity",
            "registered_duration_seconds","action","priced","original_per_side_fee_bps")}
        result["strongest"]["mean_net_bps"] = best["cases"]["20"]["net_sum"]/best["priced"]
    return result


def refresh_reporting(db, previous, now):
    """At most one successful calculation per UTC hour; fail visibly, retry next tick."""
    if previous and previous.get("state") in ("available", "no priced evidence") and previous.get("observed_at", -3600)//3600 == now//3600:
        return previous
    try:
        return reporting_summary(db, now)
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return dict(state="unavailable", observed_at=now, training_eligible=False)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # Establish a consistent SQLite read snapshot before recording observation time.
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        observed_at = int(time.time())
        report = study(db)
        report["snapshot_observed_at_utc_epoch"] = observed_at
        print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
