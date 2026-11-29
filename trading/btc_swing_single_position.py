"""Compare 72-hour BTC/USD paper strategies without overlapping positions."""
import argparse
from bisect import bisect_left
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean, pstdev

from .btc_hourly_payoff import expected_payoff, fit_payoff
from .btc_style_research import CANDLE_SLIPPAGE, D, HOUR, POLICY, SIZE, read_candles, swing_cases
from .pretraining import FINAL_TEST_FROM


HOLD = 72 * HOUR
LAG = HOUR
MONTHS = tuple(f"2026-{month:02d}-01" for month in range(2, 8))


def utc_day(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def evaluate(candles, rows, selects, start, end, *, fee_rate=POLICY.fee_rate, slippage=CANDLE_SLIPPAGE):
    if end > utc_day(FINAL_TEST_FROM.isoformat()):
        raise ValueError("Final test remains reserved")
    prices = {at: bar[0] for at, bar in candles.items() if start <= at < end}
    observed = sorted(prices)
    running = peak = drawdown = D(0)
    mark_count = pending_until = signals = skipped = entry_unpriced = unresolved = 0
    trades = []
    for decision, row in rows:
        if not start <= decision or decision + LAG + HOLD >= end or not selects(row):
            continue
        signals += 1
        if decision < pending_until:
            skipped += 1
            continue
        opened = decision + LAG
        scheduled_exit = opened + HOLD
        if opened not in prices:
            entry_unpriced += 1
            pending_until = opened
            continue
        buy_cost = prices[opened] * (1 + slippage) * SIZE * (1 + fee_rate)
        exit_index = bisect_left(observed, scheduled_exit)
        actual_exit = observed[exit_index] if exit_index < len(observed) else None
        pending_until = actual_exit if actual_exit is not None else end
        marks = []
        for at in range(opened, min(pending_until, end - HOUR) + HOUR, HOUR):
            if at not in prices:
                mark_count += 1
                continue
            proceeds = prices[at] * (1 - slippage) * SIZE * (1 - fee_rate)
            mark_pnl = proceeds - buy_cost
            marks.append(mark_pnl)
            equity = running + mark_pnl
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        trade = {"decision_utc": iso(decision), "entry_utc": iso(opened), "scheduled_exit_utc": iso(scheduled_exit),
                 "exit_utc": iso(actual_exit) if actual_exit is not None else None,
                 "pnl_usd": str(marks[-1]) if actual_exit is not None else None,
                 "last_observed_unrealized_usd": str(marks[-1]) if actual_exit is None and marks else None}
        trades.append(trade)
        if actual_exit is None:
            unresolved += 1
        else:
            running += marks[-1]
    closed = [D(trade["pnl_usd"]) for trade in trades if trade["pnl_usd"] is not None]
    return {"signals": signals, "skipped_while_position_pending": skipped,
            "entry_unpriced": entry_unpriced, "open_at_end": unresolved, "closed": len(closed),
            "profitable_closed": sum(pnl > 0 for pnl in closed),
            "net_closed_usd": str(running), "worst_closed_usd": str(min([D(0), *closed])),
            "max_observed_hourly_drawdown_usd": str(drawdown), "missing_hourly_marks": mark_count,
            "delayed_exits": sum(trade["exit_utc"] is not None
                                 and trade["exit_utc"] != trade["scheduled_exit_utc"] for trade in trades),
            "trades": trades}


def fit_before(rows, end):
    complete = [row for at, row in rows if at + LAG + HOLD < end and row["status"] == "closed"]
    if not complete:
        raise ValueError("No completed fitting outcomes before walk-forward month")
    columns = list(zip(*(row["features"] for row in complete)))
    scale = {"centers": [mean(col) for col in columns], "scales": [pstdev(col) or 1.0 for col in columns]}
    return {**scale, **fit_payoff(complete, scale)}


def comparison(candles, frozen):
    if not frozen or len(frozen["weights"]) != len(frozen["centers"]) + 1:
        raise ValueError("Expected the frozen 72-hour long predictor")
    rows = [(int(datetime.fromisoformat(row["at_utc"]).timestamp()), row) for row in swing_cases(candles)
            if row["style"] == "swing_72h" and row["side"] == "long"]

    def run(start, end, model):
        return {"fit_completed": model["fit_completed"], "model": evaluate(
            candles, rows, lambda row: expected_payoff(model, model, row["features"]) > 0, start, end,
        ), "momentum": evaluate(candles, rows, lambda row: row["momentum"], start, end),
            "cash": evaluate(candles, rows, lambda _: False, start, end)}

    return {
        "paper_size_btc": str(SIZE), "hold_hours": 72, "entry_lag_hours": 1,
        "assumed_fee_per_leg": str(POLICY.fee_rate), "assumed_slippage_per_leg": str(CANDLE_SLIPPAGE),
        "jul_aug_frozen": run(utc_day("2026-07-01"), utc_day(FINAL_TEST_FROM.isoformat()), frozen),
        "earlier_walk_forward": {left[:7]: run(utc_day(left), utc_day(right), fit_before(rows, utc_day(left)))
                                 for left, right in zip(MONTHS, MONTHS[1:])},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--frozen-comparison", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    frozen = json.loads(args.frozen_comparison.read_text(encoding="utf-8"))["swing_72h/long"]["predictor"]
    result = comparison(read_candles(args.candles), frozen)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
