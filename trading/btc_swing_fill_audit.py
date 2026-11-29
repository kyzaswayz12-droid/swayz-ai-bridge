"""Attribute candle replay P&L and audit available top-of-book execution endpoints."""
import argparse
from collections import Counter
import csv
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path

from .btc_style_research import CANDLE_SLIPPAGE, HOUR, POLICY, SIZE, read_candles
from .btc_swing_context_data import FINAL, VENUES
from .btc_swing_single_position import D
from .execution_checks import SECOND_US, history_from_snapshots, paper_fill

LATENCIES = (1, 5)
SUBMIT_OFFSET = 1
STRATEGIES = ("current", "payoff", "learned_decision", "learned_without_risk_limit", "dip_rule", "cash")


def stamp(value):
    return int(datetime.fromisoformat(value).timestamp())


def candle_costs(candles, trade):
    entry, exit_ = [candles[stamp(trade[key])][0] for key in ("entry_utc", "exit_utc")]
    buy, sell = entry * (1 + CANDLE_SLIPPAGE), exit_ * (1 - CANDLE_SLIPPAGE)
    gross = (exit_ - entry) * SIZE
    fees = (buy + sell) * SIZE * POLICY.fee_rate
    slippage = ((buy - entry) + (exit_ - sell)) * SIZE
    net = (sell - buy) * SIZE - fees
    if abs(net - D(trade["pnl_usd"])) > D("0.000000001"):
        raise ValueError("Candle replay attribution does not reconcile")
    return {"gross_price_move_usd": gross, "fees_usd": fees, "slippage_usd": slippage, "net_usd": net}


def quote_histories(paths, targets):
    views = {}
    interval = HOUR * SECOND_US
    first_offset = SUBMIT_OFFSET * SECOND_US - POLICY.max_quote_age_us
    last_offset = (SUBMIT_OFFSET + max(LATENCIES)) * SECOND_US
    for path in paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                available = int(row["available_at_us"])
                if available >= FINAL * SECOND_US:
                    continue
                hour, offset = divmod(available, interval)
                if offset >= interval + first_offset:
                    hour, offset = hour + 1, offset - interval
                if hour * HOUR not in targets or not first_offset <= offset <= last_offset:
                    continue
                venue = row["venue"]
                if venue not in VENUES or row["instrument"] != "BTC/USD":
                    continue
                received = int(row["source_received_at_us"])
                if received > available or received < hour * interval + first_offset:
                    continue
                key = (venue, available)
                if key not in views or received > int(views[key]["source_received_at_us"]):
                    views[key] = row
    return {venue: history_from_snapshots(views.values(), venue) for venue in VENUES}


def endpoint(histories, venue, at, latency, side):
    peer = next(item for item in VENUES if item != venue)
    start = (at + SUBMIT_OFFSET) * SECOND_US
    stop = start + latency * SECOND_US
    policy = replace(POLICY, latency_us=latency * SECOND_US)
    views = {market: {phase: histories[market].at(as_of) for phase, as_of in (("submit", start), ("arrival", stop))}
             for market in VENUES}
    fresh = all(book is not None and 0 <= as_of - book.received_at_us <= policy.max_quote_age_us
                for data in views.values() for phase, as_of in (("submit", start), ("arrival", stop))
                for book in (data[phase],))
    result = paper_fill(histories[venue], histories[peer], at_us=start, side=side, quantity=SIZE, policy=policy)
    arrival = views[venue]["arrival"]
    snapshot = {"spread_bps": arrival.spread_bps,
                "top_size_btc": arrival.ask_size if side == "buy" else arrival.bid_size,
                "size_covered": (arrival.ask_size if side == "buy" else arrival.bid_size) >= SIZE,
                "source_received_at_us": arrival.received_at_us
                } if arrival is not None and 0 <= stop - arrival.received_at_us <= policy.max_quote_age_us and all(
                    v.is_finite() for v in (arrival.bid, arrival.ask, arrival.bid_size, arrival.ask_size)
                ) and 0 < arrival.bid <= arrival.ask and min(arrival.bid_size, arrival.ask_size) >= 0 else None
    return {"fresh_paired_quotes": fresh, "primary_arrival": snapshot, **result}


def audit(candles, reference, paths):
    trades = {name: [t for period in reference.values() for t in period["policies"][name]["base"]["trades"]]
              for name in STRATEGIES}
    targets = {stamp(trade[key]) for strategy in trades.values() for trade in strategy
               for key in ("entry_utc", "exit_utc") if trade[key] is not None}
    if any(at >= FINAL for at in targets):
        raise ValueError("Final-test execution endpoints remain reserved")
    histories = quote_histories(paths, targets)
    market = {(at, venue, latency, side): endpoint(histories, venue, at, latency, side)
              for at in targets for venue in VENUES for latency in LATENCIES for side in ("buy", "sell")}
    report = {}
    for name, positions in trades.items():
        attribution = []
        for trade in positions:
            if trade["exit_utc"] is None:
                continue
            at, end = (stamp(trade[k]) for k in ("entry_utc", "exit_utc"))
            fills = {}
            for venue in VENUES:
                for latency in LATENCIES:
                    buy = market[at, venue, latency, "buy"]
                    sell = market[end, venue, latency, "sell"]
                    pnl = ((sell["price"] - buy["price"]) * SIZE - buy["fee_usd"] - sell["fee_usd"]
                           if buy["status"] == sell["status"] == "filled" else None)
                    fills[f"{venue}_{latency}s"] = {"buy": buy, "sell": sell, "quote_pnl_usd": pnl}
            attribution.append({**trade, **candle_costs(candles, trade), "quote_audit": fills})
        coverage = {}
        for venue in VENUES:
            for latency in LATENCIES:
                tag = f"{venue}_{latency}s"
                matched = [trade["quote_audit"][tag] for trade in attribution]
                coverage[tag] = {
                    "fresh_paired_entries": sum(m["buy"]["fresh_paired_quotes"] for m in matched),
                    "fresh_paired_exits": sum(m["sell"]["fresh_paired_quotes"] for m in matched),
                    "filled_entries": sum(m["buy"]["status"] == "filled" for m in matched),
                    "filled_exits": sum(m["sell"]["status"] == "filled" for m in matched),
                    "round_trips": sum(m["quote_pnl_usd"] is not None for m in matched),
                    "buy_sell_status": dict(Counter(f"{side}:{m[side].get('reason',m[side]['status'])}"
                                                     for m in matched for side in ("buy","sell"))),
                }
        money = {key: sum((t[key] for t in attribution), D(0))
                 for key in ("gross_price_move_usd", "fees_usd", "slippage_usd", "net_usd")}
        report[name] = {"closed_trades": len(attribution), "candle_attribution": money,
                        "quote_coverage": coverage, "trades": attribution}
    return {"unique_execution_hours": len(targets), "strategies": report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    parser.add_argument("--quotes", type=Path, action="append", required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        batch = read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    report = audit(candles, json.loads(args.reference.read_text()), args.quotes)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, default=str, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
