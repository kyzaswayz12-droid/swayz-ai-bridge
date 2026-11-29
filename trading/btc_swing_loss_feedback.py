"""Diagnose swing losses and test a past-outcome rule for abstaining."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from .btc_style_research import CANDLE_SLIPPAGE, POLICY, SIZE, read_candles, swing_cases
from .btc_swing_hybrid import example_features, identify_leaf
from .btc_swing_single_position import D, evaluate, utc_day

MIN_COMPLETED_TRADES = 5
MIN_LOSING_FRACTION = 0.60


def timestamp(value):
    return int(datetime.fromisoformat(value).timestamp())


def market_context(features):
    weekly = "week_up" if features[1] > 0 else "week_flat_or_down"
    monthly = "month_up" if features[2] > 0 else "month_flat_or_down"
    return f"{weekly}/{monthly}"


def policies_from_past(history, start):
    by_context = defaultdict(list)
    for row in history:
        if row["closed_at"] < start:
            by_context[row["context"]].append(row)
    output = {}
    for context, rows in by_context.items():
        outcomes = [float(row["net_usd"]) for row in rows]
        losing_fraction = sum(value < 0 for value in outcomes) / len(outcomes)
        sample_mean = mean(outcomes)
        output[context] = {
            "completed": len(outcomes), "losing_fraction": losing_fraction, "mean_net_usd": sample_mean,
            "forecast_bias_bps": mean(row["forecast_bps"] - row["actual_bps"] for row in rows),
            "block": len(outcomes) >= MIN_COMPLETED_TRADES and losing_fraction >= MIN_LOSING_FRACTION
            and sample_mean < 0,
        }
    return output


def diagnose_trade(candles, trade):
    opened, closed = (timestamp(trade[key]) for key in ("entry_utc", "exit_utc"))
    entry, exit_price = candles[opened][0], candles[closed][0]
    gross = (exit_price - entry) * SIZE
    net = D(trade["pnl_usd"])
    if gross < 0:
        outcome = "adverse_price_move"
    elif net < 0:
        outcome = "costs_exceeded_price_gain"
    else:
        outcome = "nonnegative_after_costs"
    initial_cash_outlay = entry * (1 + CANDLE_SLIPPAGE) * (1 + POLICY.fee_rate) * SIZE
    return {
        "closed_at": closed, "outcome": outcome, "gross_usd": str(gross), "net_usd": str(net),
        "cost_usd": str(gross - net), "actual_bps": float(net / initial_cash_outlay * 10_000),
    }


def experiment(candles, reference):
    original = {row["at_utc"]: row for row in swing_cases(candles)
                if row["style"] == "swing_72h" and row["side"] == "long"}
    output = {}
    for group, periods in reference.items():
        history = []
        output[group] = {}
        for start, fold in periods.items():
            end = fold["end_exclusive"]
            first, last = map(utc_day, (start, end))
            state = policies_from_past(history, first)
            rows = []
            by_decision = {}
            for row in fold["forecasts"]:
                decision = row["decision_utc"]
                at = timestamp(decision)
                features = example_features(candles, at, original[decision]["features"])
                context = market_context(features)
                model = fold["fits"]["hybrid"]
                work = {
                    "forecast_bps": row["hybrid"], "context": context, "features": features,
                    "leaves": [identify_leaf(tree, features) for tree in model["trees"]],
                    "blocked_context": state.get(context, {}).get("block", False),
                }
                rows.append((at, work))
                by_decision[decision] = work

            model_replay = evaluate(candles, rows, lambda r: r["forecast_bps"] > 0, first, last)
            if model_replay != fold["policies"]["hybrid"]["base"]:
                raise ValueError("Baseline differs from the original hybrid replay")
            selects = lambda row: row["forecast_bps"] > 0 and not row["blocked_context"]
            adapted = evaluate(candles, rows, selects, first, last)
            stress = evaluate(candles, rows, selects, first, last, fee_rate=2 * POLICY.fee_rate,
                              slippage=2 * CANDLE_SLIPPAGE)
            diagnoses = []
            for trade in model_replay["trades"]:
                if trade["pnl_usd"] is None:
                    continue
                case = by_decision[trade["decision_utc"]]
                diagnosis = diagnose_trade(candles, trade)
                diagnoses.append({**trade, **case, **diagnosis,
                                  "forecast_error_bps": case["forecast_bps"] - diagnosis["actual_bps"]})
            history.extend(diagnoses)
            output[group][start] = {
                "end_exclusive": end, "feedback_available_at_start": state, "original": model_replay,
                "adapted": adapted, "original_double_cost": fold["policies"]["hybrid"]["double_cost"],
                "adapted_double_cost": stress, "diagnoses": diagnoses,
                "blocked_original_trades": sum(row["blocked_context"] for row in diagnoses),
                "blocked_original_winners": sum(row["blocked_context"] and D(row["net_usd"]) > 0
                                                for row in diagnoses),
                "blocked_original_losers": sum(row["blocked_context"] and D(row["net_usd"]) < 0
                                               for row in diagnoses),
            }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", action="append", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        batch = read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    report = experiment(candles, json.loads(args.reference.read_text(encoding="utf-8")))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
