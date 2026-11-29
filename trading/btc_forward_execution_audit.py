"""Measure paper execution costs from the frozen December dip trial ledger."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from statistics import median

from .forward_paper_dip import canonical, manifest


BPS = Decimal(10_000)
HISTORICAL_SIDE_BPS = Decimal(13)


def measure(side, evidence, venue):
    """Use the venue's submission midpoint for a signed-side execution benchmark."""
    book = evidence["books"]["submit"][venue]
    mid = (Decimal(book["bids"][0][0]) + Decimal(book["asks"][0][0])) / 2
    quantity = Decimal(evidence["quantity_btc"])
    notional = Decimal(evidence["notional_usd"])
    vwap = notional / quantity
    direction = 1 if side == "buy" else -1
    fee_bps = Decimal(evidence["fee_usd"]) / (quantity * mid) * BPS
    arrival = evidence["books"]["arrival"][venue]
    arrival_mid = (Decimal(arrival["bids"][0][0]) + Decimal(arrival["asks"][0][0])) / 2
    price_bps = direction * (vwap - mid) / mid * BPS
    midpoint_move_bps = direction * (arrival_mid - mid) / mid * BPS
    return {
        "price_bps": float(price_bps),
        "fee_bps": float(fee_bps),
        "all_in_bps": float(price_bps + fee_bps),
        "extra_over_13_bps": float(price_bps + fee_bps - HISTORICAL_SIDE_BPS),
        "midpoint_move_bps": float(midpoint_move_bps),
        "spread_and_depth_bps": float(price_bps - midpoint_move_bps),
    }


def describe(values):
    if not values:
        return {"count": 0}
    return {"count": len(values), "min": min(values), "median": median(values), "max": max(values)}


def audit(db):
    rules = db.execute("SELECT rules FROM trial WHERE id=1").fetchone()
    if rules is None or rules[0] != canonical(manifest()):
        raise ValueError("Ledger does not match the frozen December manifest")
    output = {"venues": {}, "attempts": []}
    states = defaultdict(Counter)
    costs = defaultdict(list)
    pairs = defaultdict(dict)
    decisions = set()
    rows = db.execute("""SELECT a.venue,a.decision,a.side,a.slot,a.evidence,p.original_exit
        FROM attempts a JOIN positions p USING (venue,decision)
        ORDER BY a.slot,a.venue,a.side""")
    for venue, decision, side, slot, raw, original_exit in rows:
        decisions.add(decision)
        evidence = json.loads(raw)
        state = evidence["state"]
        states[venue][f"{side}_{state}"] += 1
        row = {"venue": venue, "decision": decision, "side": side, "slot": slot, "state": state}
        if side == "sell":
            row["late_exit"] = slot > original_exit
        if state == "filled":
            row.update(measure(side, evidence, venue))
            costs[venue, side].append(row["all_in_bps"])
            pairs[venue, decision][side] = row["all_in_bps"]
        output["attempts"].append(row)
    for venue in manifest()["venues"]:
        round_trips = [legs["buy"] + legs["sell"] for (exchange, _), legs in pairs.items()
                       if exchange == venue and set(legs) == {"buy", "sell"}]
        output["venues"][venue] = {
            "attempts_by_state": dict(states[venue]),
            "positions_by_state": dict(db.execute(
                "SELECT state,COUNT(*) FROM positions WHERE venue=? GROUP BY state", (venue,)
            )),
            "late_exit_fills": sum(row["venue"] == venue and row["state"] == "filled"
                                   and row.get("late_exit", False) for row in output["attempts"]),
            "buy_all_in_bps": describe(costs[venue, "buy"]),
            "sell_all_in_bps": describe(costs[venue, "sell"]),
            "paired_all_in_bps": describe(round_trips),
        }
    output["unique_attempted_signal_times"] = len(decisions)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    with sqlite3.connect(args.ledger.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        print(json.dumps(audit(db), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
