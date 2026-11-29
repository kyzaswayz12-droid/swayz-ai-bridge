"""Compare BTC/USD holding periods with long and paper-short simulations."""
import argparse
from collections import defaultdict
import csv
from datetime import datetime, timezone
from math import isfinite, sqrt
import json
from pathlib import Path
from statistics import mean, pstdev

from .btc_execution_learner import DECISION_OFFSET, POLICY, SECOND, VENUES, read_snapshots
from .btc_hourly_model import FEATURES, decision_features, policy_summary
from .btc_hourly_payoff import expected_payoff, fit_payoff
from .execution_checks import D, paper_fill
from .pretraining import data_split

SIZE = D("0.001")
SHORT_APR = D("0.05")
SECONDS_PER_YEAR = 365 * 24 * 3600
CANDLE_SLIPPAGE = D("0.0003")
BOOK_HORIZONS = {"scalp_5m": 300, "intraday_1h": 3600}
SWING_HORIZONS = {"swing_24h": 24 * 3600, "swing_72h": 72 * 3600}
SIDES = ("long", "short")
HOUR = 3600


def split_at(seconds):
    return data_split(datetime.fromtimestamp(seconds, timezone.utc).date())


def net_result(entry, exit_price, entry_fee, exit_fee, side, duration):
    notional = SIZE * entry
    direction = 1 if side == "long" else -1
    borrow = notional * SHORT_APR * duration / SECONDS_PER_YEAR if side == "short" else D(0)
    pnl = direction * (exit_price - entry) * SIZE - entry_fee - exit_fee - borrow
    return {"status": "closed", "reason": "", "net_bps": float(pnl / (notional + entry_fee) * 10000),
            "target": int(pnl > 0), "borrow_usd": str(borrow)}


def book_outcome(primary, peer, at, side, horizon):
    entry_side, exit_side = ("buy", "sell") if side == "long" else ("sell", "buy")
    entry = paper_fill(primary, peer, at_us=at, side=entry_side, quantity=SIZE, policy=POLICY)
    if entry["status"] != "filled":
        return {"status": "entry_unfilled", "reason": entry.get("reason", entry["status"])}
    result = paper_fill(primary, peer, at_us=at + horizon * SECOND, side=exit_side, quantity=SIZE, policy=POLICY)
    if result["status"] != "filled":
        return {"status": "exit_unfilled", "reason": result.get("reason", result["status"])}
    return net_result(entry["price"], result["price"], entry["fee_usd"], result["fee_usd"], side, horizon)


def case(base, style, side, feature_values, result, momentum_cutoff):
    signal = feature_values[0] if side == "long" else -feature_values[0]
    return {**base, "style": style, "side": side, "features": feature_values,
            "momentum": signal >= momentum_cutoff, "target": None, "net_bps": None, **result}


def book_cases(feature_paths, quote_paths):
    histories = read_snapshots(quote_paths)
    seen = set()
    for path in feature_paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                stamp = datetime.fromisoformat(row["available_at_utc"])
                venue = row["venue"]
                if stamp.utcoffset() != timezone.utc.utcoffset(None) or stamp.second or stamp.microsecond:
                    raise ValueError("Expected whole UTC minute boundaries")
                at = int(stamp.timestamp())
                split = split_at(at)
                if split == "final_test":
                    raise ValueError("Final-test features are reserved")
                if row["split"] != split or (venue, at) in seen or venue not in VENUES:
                    raise ValueError("Invalid or duplicate UTC decision minute")
                seen.add((venue, at))
                if stamp.hour == 0 and stamp.minute == 0:
                    continue
                features = decision_features(row)
                base = {"at_utc": stamp.isoformat(), "day": stamp.date().isoformat(), "venue": venue, "split": split}
                primary = histories[split, venue]
                peer = histories[split, VENUES[1 - VENUES.index(venue)]]
                for style, horizon in BOOK_HORIZONS.items():
                    finish = datetime.fromtimestamp(at + horizon, timezone.utc)
                    if finish.date() != stamp.date():
                        continue
                    for side in SIDES:
                        result = book_outcome(primary, peer, at * SECOND + DECISION_OFFSET, side, horizon)
                        yield case(base, style, side, features, result, 15)


def read_candles(path):
    candles = {}
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            at = int(row["bucket_start_seconds"])
            if split_at(at) == "final_test":
                raise ValueError("Final-test candles are reserved")
            opening, close, volume = (D(row[name]) for name in ("open", "close", "volume"))
            if (at % HOUR or at in candles or not all(value.is_finite() for value in (opening, close, volume))
                    or min(opening, close) <= 0 or volume < 0):
                raise ValueError("Invalid or duplicate hourly candle")
            candles[at] = opening, close, volume
    return candles


def candle_outcome(entry_open, exit_open, side, horizon):
    sign = 1 if side == "long" else -1
    entry = entry_open * (1 + sign * CANDLE_SLIPPAGE)
    exit_price = exit_open * (1 - sign * CANDLE_SLIPPAGE)
    return net_result(entry, exit_price, entry * SIZE * POLICY.fee_rate, exit_price * SIZE * POLICY.fee_rate,
                      side, horizon)


def swing_cases(candles):
    if not candles:
        return
    last = max(candles)
    for latest in sorted(candles):
        historical = [candles.get(t) for t in range(latest - 24 * HOUR, latest + HOUR, HOUR)]
        if any(bar is None for bar in historical):
            continue
        decision = latest + HOUR
        split = split_at(decision)
        if split == "final_test":
            continue
        day = datetime.fromtimestamp(decision, timezone.utc)
        closes = [float(bar[1]) for bar in historical]
        moves = [(right / left - 1) * 10000 for left, right in zip(closes, closes[1:])]
        features = decision_features({
            "return_15m_bps": (closes[-1] / closes[0] - 1) * 10000,
            "realized_volatility_15m_bps": sqrt(sum(move ** 2 for move in moves)),
            "spread_bps": "0", "traded_btc_last_minute": str(historical[-1][2]),
            "utc_day_type": "weekend" if day.weekday() >= 5 else "weekday", "venue": "coinbase",
        })
        base = {"at_utc": day.isoformat(), "day": day.date().isoformat(), "venue": "coinbase", "split": split}
        # One-hour separation from signal availability to the next simulated entry.
        entry = decision + HOUR
        for style, horizon in SWING_HORIZONS.items():
            exit_at = entry + horizon
            if exit_at > last or split_at(exit_at) != split:
                continue  # Preserve chronology at dataset and split boundaries.
            complete = all(t in candles for t in range(decision, exit_at + HOUR, HOUR))
            for side in SIDES:
                result = candle_outcome(candles[entry][0], candles[exit_at][0], side, horizon) if complete else {
                    "status": "exit_unfilled", "reason": "hourly_price_coverage_incomplete",
                }
                yield case(base, style, side, features, result, 100)


def compare(cases):
    groups = defaultdict(lambda: defaultdict(list))
    for row in cases:
        groups[(row["style"], row["side"])][row["split"]].append(row)
    output = {}
    for (style, side), split in sorted(groups.items()):
        earlier, later = split["fit"], split["validation"]
        report = {"fit_candidates": len(earlier), "validation_candidates": len(later),
                  "fit_dates": sorted({row["day"] for row in earlier}),
                  "validation_dates": sorted({row["day"] for row in later}),
                  "momentum": policy_summary(later, lambda row: row["momentum"]),
                  "sit_out": policy_summary(later, lambda _: False)}
        complete = [row for row in earlier if row["status"] == "closed"]
        if later and {row["target"] for row in complete} == {0, 1}:
            columns = list(zip(*(row["features"] for row in complete)))
            scale = {"centers": [mean(column) for column in columns],
                     "scales": [pstdev(column) or 1.0 for column in columns]}
            model = fit_payoff(earlier, scale)
            names = (("past_24h_return_bps", "past_24h_hourly_volatility_bps", "spread_unavailable",
                      "log_last_hour_btc_volume", "weekend", "coinbase") if style in SWING_HORIZONS else FEATURES)
            report["predictor"] = {"features": names, **scale, **model}
            report["payoff"] = policy_summary(
                later, lambda row: expected_payoff(model, scale, row["features"]) > 0,
            )
        else:
            report["predictor"] = None
        output[f"{style}/{side}"] = report
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, nargs="+", required=True)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args()
    cases = [*book_cases(args.features, args.quotes), *swing_cases(read_candles(args.candles))]
    report = compare(cases)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    fields = ["at_utc", "day", "venue", "split", "style", "side", "features", "momentum",
              "status", "reason", "target", "net_bps", "borrow_usd"]
    with args.labels.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(cases)


if __name__ == "__main__":
    main()
