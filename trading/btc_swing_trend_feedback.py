"""Replay a broader-trend rule and test learning from earlier forecast errors."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from .btc_hourly_payoff import expected_payoff
from .btc_style_research import CANDLE_SLIPPAGE, HOUR, POLICY, read_candles, swing_cases
from .btc_swing_single_position import HOLD, LAG, MONTHS, evaluate, fit_before, iso, utc_day
from .pretraining import FINAL_TEST_FROM

TREND_HOURS = 7 * 24
CAUTIOUS_WEIGHT = 0.5
CAUTIOUS_CAP_BPS = 25
HISTORICAL_MONTHS = ("2025-09-01", "2025-10-01", "2025-11-01", "2025-12-01",
                     "2026-01-01", "2026-02-01")


def broader_trend(candles, decision):
    latest = decision - HOUR
    first = latest - TREND_HOURS * HOUR
    if any(at not in candles for at in range(first, latest + HOUR, HOUR)):
        return None
    return float((candles[latest][1] / candles[first][1] - 1) * 10_000)


def regime(trend_bps):
    return "up" if trend_bps > 0 else "flat_or_down"


def corrections_before(history, start):
    errors = defaultdict(list)
    for row in history:
        if row["outcome_at"] < start:
            errors[row["regime"]].append(row["actual_bps"] - row["predicted_bps"])
    return {name: {"examples": len(values), "shift_bps": mean(values)}
            for name, values in errors.items()}


def error_summary(rows, forecast_key):
    resolved = [row for row in rows if row["actual_bps"] is not None]
    return {
        "completed": len(resolved),
        "false_buy": sum(row[forecast_key] > 0 and row["actual_bps"] <= 0 for row in resolved),
        "missed_positive": sum(row[forecast_key] <= 0 and row["actual_bps"] > 0 for row in resolved),
        "mean_absolute_error_bps": mean(abs(row[forecast_key] - row["actual_bps"]) for row in resolved)
        if resolved else None,
    }


def cautious_shift(shift_bps):
    return max(-CAUTIOUS_CAP_BPS, min(CAUTIOUS_CAP_BPS, CAUTIOUS_WEIGHT * shift_bps))


def experiment(candles, frozen, *, historical=False, cost_stress=False):
    cases = [(int(datetime.fromisoformat(row["at_utc"]).timestamp()), row)
             for row in swing_cases(candles) if row["style"] == "swing_72h" and row["side"] == "long"]
    boundaries = HISTORICAL_MONTHS if historical else (*MONTHS, FINAL_TEST_FROM.isoformat())
    history = []
    output = {}
    for start_date, end_date in zip(boundaries, boundaries[1:]):
        start, end = utc_day(start_date), utc_day(end_date)
        is_frozen = start_date == MONTHS[-1]
        model = frozen if is_frozen else fit_before(cases, start)
        adjustments = corrections_before(history, start)
        comparable = []
        missing_trend = 0
        for at, row in cases:
            if at < start or at + LAG + HOLD >= end:
                continue
            trend = broader_trend(candles, at)
            if trend is None:
                missing_trend += 1
                continue
            market = regime(trend)
            forecast = expected_payoff(model, model, row["features"])
            shift = adjustments.get(market, {}).get("shift_bps", 0)
            actual = row["net_bps"]
            outcome_at = at + LAG + HOLD
            record = {
                "decision_utc": iso(at), "regime": market, "trend_bps": trend,
                "past_24h_bps": row["features"][0], "momentum": row["momentum"],
                "predicted_bps": forecast, "adjusted_bps": forecast + shift,
                "cautious_bps": forecast + cautious_shift(shift),
                "actual_bps": actual, "forecast_error_bps": forecast - actual if actual is not None else None,
                "outcome_available_utc": iso(outcome_at) if actual is not None else None,
            }
            comparable.append((at, record))
            if actual is not None:
                history.append({**record, "outcome_at": outcome_at})

        selectors = {
            "model": lambda row: row["predicted_bps"] > 0,
            "momentum": lambda row: row["momentum"],
            "dip": lambda row: row["past_24h_bps"] < 0,
            "dip_in_uptrend": lambda row: row["past_24h_bps"] < 0 and row["regime"] == "up",
            "feedback_model": lambda row: row["adjusted_bps"] > 0,
            "cautious_model": lambda row: row["cautious_bps"] > 0,
            "cash": lambda _: False,
        }
        policies = {name: evaluate(candles, comparable, choose, start, end)
                    for name, choose in selectors.items()}
        trades = {name: {trade["decision_utc"]: trade for trade in policy["trades"]}
                  for name, policy in policies.items()}
        for _, row in comparable:
            decision = row["decision_utc"]
            row["policies"] = {
                name: "open_at_end" if decision in trades[name] and trades[name][decision]["pnl_usd"] is None
                else "closed" if decision in trades[name]
                else "selected_without_trade" if choose(row)
                else "no_signal"
                for name, choose in selectors.items()
            }
        records = [row for _, row in comparable]
        output[start_date] = {
            "end_exclusive": end_date, "fitting_outcomes": model["fit_completed"],
            "missing_full_week": missing_trend, "prior_error_corrections": adjustments,
            "policies": policies,
            "errors": {name: {key: error_summary([row for row in records if row["regime"] == name], key)
                              for key in ("predicted_bps", "adjusted_bps", "cautious_bps")}
                       for name in ("up", "flat_or_down")},
            "forecasts": records,
        }
        if cost_stress:
            output[start_date]["double_cost_policies"] = {
                name: evaluate(candles, comparable, choose, start, end,
                               fee_rate=2 * POLICY.fee_rate, slippage=2 * CANDLE_SLIPPAGE)
                for name, choose in selectors.items()
            }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--frozen-comparison", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--historical-candles", type=Path,
                        help="Run separate September 2025 through January 2026 checks with doubled costs")
    args = parser.parse_args()
    frozen = json.loads(args.frozen_comparison.read_text(encoding="utf-8"))["swing_72h/long"]["predictor"]
    candles = read_candles(args.candles)
    if args.historical_candles:
        historical = read_candles(args.historical_candles)
        if historical.keys() & candles.keys():
            parser.error("Historical and development candle files overlap")
        results = {
            "development": experiment(candles, frozen, cost_stress=True),
            "earlier_history": experiment(historical | candles, frozen, historical=True, cost_stress=True),
        }
    else:
        results = experiment(candles, frozen)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(results, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
