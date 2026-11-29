"""Measure paper execution costs from the frozen December dip trial ledger."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from statistics import median

from .forward_paper_dip import LAG, canonical, manifest


BPS = Decimal(10_000)
HISTORICAL_SIDE_BPS = Decimal(13)
OTHER_COST_BPS = Decimal(3)
UK_ENTRY_TAKER_BPS = {"coinbase": Decimal(50), "kraken": Decimal(80)}
FEE_REFERENCE_DATE = "2026-11-29"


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


def midpoint(evidence, venue):
    book = evidence["books"]["submit"][venue]
    return (Decimal(book["bids"][0][0]) + Decimal(book["asks"][0][0])) / 2


def scenario(entry_mid, exit_mid, quantity, fee_bps):
    # Reference and fee-tier sensitivities use the same midpoint and 3 bps
    # adverse execution allowance on each leg.
    buy = entry_mid * (1 + OTHER_COST_BPS / BPS)
    sell = exit_mid * (1 - OTHER_COST_BPS / BPS)
    paid = buy * (1 + fee_bps / BPS)
    received = sell * (1 - fee_bps / BPS)
    return {"net_usd": float((received - paid) * quantity),
            "net_bps": float((received / paid - 1) * BPS)}


def score_closed_trips(db, executions):
    trips = []
    for venue, decision, entry, original, due, net in db.execute(
        "SELECT venue,decision,entry_at,original_exit,due,pnl FROM positions "
        "WHERE state='closed' ORDER BY venue,decision"
    ):
        row = {"venue": venue, "decision": decision, "entry_slot": entry, "exit_slot": due,
               "entry_lag_seconds": entry - decision, "entry_lag_matches_manifest": entry - decision == LAG,
               "original_exit": original, "late_exit": due > original, "late_seconds": due - original,
               "ledger_net_usd": float(Decimal(net))}
        buy = executions.get((venue, decision, "buy", entry))
        sell = executions.get((venue, decision, "sell", due))
        if buy is None or sell is None or buy["quantity_btc"] != sell["quantity_btc"]:
            trips.append({**row, "comparison_state": "missing_or_inconsistent_fill_evidence"})
            continue
        entry_mid, exit_mid = midpoint(buy, venue), midpoint(sell, venue)
        quantity = Decimal(buy["quantity_btc"])
        adjusted_buy = entry_mid * (1 + OTHER_COST_BPS / BPS)
        adjusted_sell = exit_mid * (1 - OTHER_COST_BPS / BPS)
        break_even_fee = (adjusted_sell - adjusted_buy) / (adjusted_sell + adjusted_buy) * BPS
        trips.append({**row, "comparison_state": "scored",
                      "break_even_fee_bps_per_side": float(break_even_fee),
                      "high_volume_tier_26bps_assumption": scenario(entry_mid, exit_mid, quantity, Decimal(10)),
                      "uk_public_taker_scenario": scenario(entry_mid, exit_mid, quantity, UK_ENTRY_TAKER_BPS[venue])})
    return trips


def summarize_trips(trips):
    scored = [trip for trip in trips if trip["comparison_state"] == "scored"]
    return {"closed": len(trips), "scored": len(scored),
            "high_volume_tier_26bps_net_usd": sum(t["high_volume_tier_26bps_assumption"]["net_usd"] for t in scored) if scored else None,
            "uk_public_taker_net_usd": sum(t["uk_public_taker_scenario"]["net_usd"] for t in scored) if scored else None,
            "ledger_net_usd": sum(t["ledger_net_usd"] for t in trips) if trips else None}


def audit(db):
    rules = db.execute("SELECT rules FROM trial WHERE id=1").fetchone()
    if rules is None or rules[0] != canonical(manifest()):
        raise ValueError("Ledger does not match the frozen December manifest")
    output = {"venues": {}, "attempts": []}
    states = defaultdict(Counter)
    costs = defaultdict(list)
    pairs = defaultdict(dict)
    decisions = set()
    executions = {}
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
            executions[venue, decision, side, slot] = evidence
            row.update(measure(side, evidence, venue))
            costs[venue, side].append(row["all_in_bps"])
            pairs[venue, decision][side] = row["all_in_bps"]
        output["attempts"].append(row)
    trips = score_closed_trips(db, executions)
    output["round_trips"] = trips
    output["fee_sensitivity"] = {"source_as_of": FEE_REFERENCE_DATE,
                                 "high_volume_tier_assumption": {
                                     "fee_bps_per_side": 10, "round_trip_bps": 26,
                                     "label": "High-volume-tier assumption (26 bps round trip)"},
                                 "promotion_fee_gate_bps_per_side": 17,
                                 "promotion_gate_status": "closed_no_verified_fee_route_at_intended_size",
                                 "published_uk_entry_taker_bps": {v: int(f) for v, f in UK_ENTRY_TAKER_BPS.items()},
                                 "non_fee_bps_per_side": int(OTHER_COST_BPS)}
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
            "on_time_cost_scenarios": summarize_trips([r for r in trips if r["venue"] == venue and not r["late_exit"]]),
            "late_cost_scenarios": summarize_trips([r for r in trips if r["venue"] == venue and r["late_exit"]]),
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
