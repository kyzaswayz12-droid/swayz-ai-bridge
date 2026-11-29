"""Audit BTC/USD replay decisions and evaluate a minimum-return lesson."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from .btc_style_research import CANDLE_SLIPPAGE, POLICY, SIZE, read_candles
from .btc_swing_context_data import macro_timeline
from .btc_swing_context_experiment import observations, values
from .btc_swing_hybrid import identify_leaf
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day

ORIGIN = "2025-10-09T03:00:00+00:00"
MIN_EDGE_BPS = 25
GROUPS = ("macro", "positioning")


def selected(row, threshold, minimum=0):
    return row["expected"] > minimum and row["context"] < threshold


def decision_reason(row, threshold, executed, position_pending):
    if executed:
        return "entered"
    if row["expected"] <= 0:
        return "nonpositive_expected_return"
    if row["context"] >= threshold:
        return "risk_above_limit"
    if position_pending:
        return "position_pending_or_open"
    raise ValueError("Eligible unexecuted signal must be accounted for")


def standalone_result(candles, at):
    entered, closed = at + LAG, at + LAG + HOLD
    buy = candles[entered][0]
    sell = candles[closed][0]
    outlay = buy * SIZE * (1 + CANDLE_SLIPPAGE) * (1 + POLICY.fee_rate)
    proceeds = sell * SIZE * (1 - CANDLE_SLIPPAGE) * (1 - POLICY.fee_rate)
    gross = (sell - buy) * SIZE
    return {"available_at_utc": iso(closed), "entry_utc": iso(entered), "exit_utc": iso(closed),
            "gross_price_move_usd": str(gross), "estimated_costs_usd": str(gross - (proceeds - outlay)),
            "net_return_bps": float((proceeds - outlay) / outlay * 10_000),
            "take_usd": str(proceeds - outlay), "sit_out_usd": "0"}


def journal_rows(candles, candidates, context, model, trades):
    by_entry = {int(datetime.fromisoformat(t["decision_utc"]).timestamp()): t for t in trades}
    pending_until = 0
    threshold = model["threshold"]
    for row in candidates:
        at = row["at"]
        entry = by_entry.get(at)
        pending = at < pending_until
        reason = decision_reason(row, threshold, entry is not None, pending)
        if entry is not None:
            pending_until = int(datetime.fromisoformat(entry["exit_utc"]).timestamp())
        outcome = standalone_result(candles, at)
        if entry is not None and outcome["take_usd"] != entry["pnl_usd"]:
            raise ValueError("Journal outcome disagrees with executed replay")
        inputs = values(context[at], GROUPS)
        profitable = outcome["net_return_bps"] > 0
        alternative = "take" if profitable else "sit_out" if outcome["net_return_bps"] < 0 else "tie"
        decision = "take" if entry is not None else "sit_out"
        yield {
            "decision_utc": iso(at),
            "known_at_decision": {"expected_return_bps": row["expected"],
                                  "large_loss_probability": row["context"],
                                  "min_expected_return_bps": 0, "risk_limit": threshold,
                                  "features": dict(zip(model["features"], inputs, strict=True)),
                                  "active_tree_leaves": [identify_leaf(tree, inputs) for tree in model["trees"]]},
            "action": decision, "reason": reason,
            "review_after_close": {**outcome, "hindsight_preferred_action_on_setup": alternative,
                                   "actual_large_loss": row["event"],
                                   "forecast_error_bps": row["expected"] - outcome["net_return_bps"],
                                   "better_alternative_executable": alternative not in ("tie", decision)
                                   and not (alternative == "take" and pending)},
        }


def test_lesson(candles, reference, notes):
    lesson = notes[ORIGIN]
    if lesson["action"] != "take" or lesson["review_after_close"]["hindsight_preferred_action_on_setup"] != "sit_out":
        raise ValueError("Source decision must be a completed losing trade")
    known = lesson["review_after_close"]["available_at_utc"]
    periods = {}
    for start, fold in reference.items():
        if iso(utc_day(start)) <= known:
            continue
        a, b = map(utc_day, (start, fold["end_exclusive"]))
        threshold = fold["models"]["context"]["threshold"]
        rows = [(row["at"], row) for row in fold["forecasts"]]
        baseline = fold["policies"]["context"]
        if evaluate(candles, rows, lambda row: selected(row, threshold), a, b) != baseline["base"]:
            raise ValueError("Journal baseline differs from the original strategy")
        blocked = [trade for trade in baseline["base"]["trades"]
                   if notes[trade["decision_utc"]]["known_at_decision"]["expected_return_bps"] <= MIN_EDGE_BPS]
        original_dates = {trade["decision_utc"] for trade in baseline["base"]["trades"]}
        with_floor = evaluate(candles, rows, lambda row: selected(row, threshold, MIN_EDGE_BPS), a, b)
        periods[start] = {
            "end_exclusive": fold["end_exclusive"], "baseline": baseline, "min_edge": {
                "base": with_floor,
                "double_cost": evaluate(candles, rows, lambda row: selected(row, threshold, MIN_EDGE_BPS), a, b,
                                        fee_rate=2 * POLICY.fee_rate, slippage=2 * CANDLE_SLIPPAGE),
            },
            "blocked_winners": sum(float(trade["pnl_usd"]) > 0 for trade in blocked),
            "blocked_losers": sum(float(trade["pnl_usd"]) < 0 for trade in blocked),
            "replacement_entries": sum(trade["decision_utc"] not in original_dates for trade in with_floor["trades"]),
        }
    return {"source_decision": ORIGIN, "source_outcome_known_at_utc": known, "min_expected_return_bps": MIN_EDGE_BPS,
            "periods": periods}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    for name in ("reference", "liquidity", "macro", "derivatives", "oi", "journal", "lesson"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        batch = read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    reference = json.loads(args.reference.read_text())["hybrid"]
    liquidity = {int(k): v for k, v in json.loads(args.liquidity.read_text()).items()}
    macro = macro_timeline(json.loads(args.macro.read_text()))
    context = {row["at"]: row for row in observations(
        candles, liquidity, macro, json.loads(args.derivatives.read_text()), json.loads(args.oi.read_text()),
    )}
    notes = {}
    for period in reference.values():
        for row in journal_rows(candles, period["forecasts"], context, period["models"]["context"],
                                period["policies"]["context"]["base"]["trades"]):
            notes[row["decision_utc"]] = row
    lesson = test_lesson(candles, reference, notes)
    with args.journal.open("x", encoding="utf-8") as stream:
        for note in notes.values():
            stream.write(json.dumps(note, allow_nan=False) + "\n")
    with args.lesson.open("x", encoding="utf-8") as stream:
        json.dump(lesson, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
