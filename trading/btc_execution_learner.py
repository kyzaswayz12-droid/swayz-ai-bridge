"""Fit a paper BTC/USD fill classifier on development dates only."""
import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timezone
import csv
import json
from math import log1p
from pathlib import Path

from .execution_checks import D, ExecutionPolicy, history_from_snapshots, paper_fill
from .market_learner import AdmissionNetwork, MIN_CONFIDENCE, grade_examples
from .pretraining import FINAL_TEST_FROM, VALIDATION_FROM, data_split, grouped_calibration

SECOND = 1_000_000
DECISION_OFFSET = 875_000
POLICY = ExecutionPolicy()
VENUES = ("coinbase", "kraken")
SIZES = (D("0.001"), D("0.01"))
EPOCHS = 8
STEP = 0.015
FEATURES = (
    "buy", "coinbase", "log_size_btc_x1000", "primary_quote_age_vs_limit",
    "peer_quote_age_vs_limit", "primary_spread_vs_limit", "peer_spread_vs_limit",
    "venue_gap_vs_limit", "log_primary_depth_vs_size", "past_15m_return_vs_15bp",
    "past_15m_volatility_vs_25bp", "log_minute_volume_btc", "weekend",
)


def read_snapshots(paths, *, last_second=1):
    sample_seconds = {58, 59, *range(last_second + 1)}
    rows = defaultdict(list)
    for path in paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if row["split"] == "held_out":
                    continue
                seconds = int(row["available_at_us"]) // SECOND
                if seconds % 60 not in sample_seconds:
                    continue
                split = data_split(datetime.fromtimestamp(seconds, timezone.utc).date())
                if split != "final_test":
                    rows[split].append(row)
    return {(split, venue): history_from_snapshots(items, venue)
            for split, items in rows.items() for venue in VENUES}


def order_features(row, primary, peer, at, side, size):
    def quote_features(book):
        if book is None:
            return 4.0, 4.0
        age = (at - book.received_at_us) / POLICY.max_quote_age_us
        return age, float(book.spread_bps / POLICY.max_spread_bps)

    age, spread = quote_features(primary)
    peer_age, peer_spread = quote_features(peer)
    gap = abs(primary.midpoint - peer.midpoint) / primary.midpoint * 10000 if primary and peer else D(100)
    depth = D(0)
    if primary:
        depth = primary.ask_size if side == "buy" else primary.bid_size
        if not depth.is_finite():
            depth = D(0)
    values = (
        side == "buy", row["venue"] == "coinbase", log1p(float(size * 1000)), age, peer_age,
        spread, peer_spread, float(gap / POLICY.max_venue_gap_bps), log1p(float(depth / size)),
        float(row["return_15m_bps"]) / 15, float(row["realized_volatility_15m_bps"]) / 25,
        log1p(float(row["traded_btc_last_minute"] or 0)), row["utc_day_type"] == "weekend",
    )
    return tuple(float(max(-4, min(4, value))) for value in values)


def examples(path, histories):
    seen = set()
    for row in csv.DictReader(path):
        decision_time = datetime.fromisoformat(row["available_at_utc"])
        split = data_split(decision_time.date())
        if split == "final_test":
            raise ValueError("Final-test features are reserved")
        venue = row["venue"]
        if (split != row["split"] or venue not in VENUES or decision_time.utcoffset() != timezone.utc.utcoffset(None)
                or decision_time.second or decision_time.microsecond or (venue, decision_time) in seen):
            raise ValueError("Expected a unique, supported UTC venue minute in its chronological split")
        seen.add((venue, decision_time))
        seconds = int(decision_time.timestamp())
        at = seconds * SECOND + DECISION_OFFSET
        other, = set(VENUES) - {venue}
        history, peer_history = histories[split, venue], histories[split, other]
        book, peer = history.at(at), peer_history.at(at)
        for index, size in enumerate(SIZES):
            side = "buy" if (seconds // 60 + index + VENUES.index(venue)) % 2 == 0 else "sell"
            model_features = order_features(row, book, peer, at, side, size)
            baseline = paper_fill(history, peer_history, at_us=at, side=side, quantity=size,
                                  policy=replace(POLICY, latency_us=0))
            outcome = paper_fill(history, peer_history, at_us=at, side=side, quantity=size)
            cost_bps = None
            if outcome["status"] in ("filled", "partial"):
                signed = 1 if side == "buy" else -1
                cost = signed * (outcome["price"] / book.midpoint - 1)
                cost += outcome["fee_usd"] / (book.midpoint * outcome["filled_quantity"])
                cost_bps = float(cost * 10000)
            hour = {f"{zone}_hour": row[f"{zone}_local_time"][11:13] for zone in ("london", "new_york", "tokyo")}
            yield split, {
                **{key: row[key] for key in ("venue", "direction", "volatility", "utc_day_type", "regional_hour_overlap")},
                **hour, "day": decision_time.date().isoformat(), "size_btc": str(size),
                "features": model_features, "accepted": outcome["status"] == "filled",
                "result": outcome.get("reason", outcome["status"]),
                "rule_accepts": baseline["status"] == "filled", "cost_bps": cost_bps,
            }


def evaluate(network, fit, validation):
    predictions = [{**row, "score": network.forward(row["features"])[2]} for row in validation]
    cases = [(row["features"], row["accepted"]) for row in validation]
    outcomes = Counter(row["result"] for row in predictions)
    calibration = grouped_calibration([row["accepted"] for row in fit], predictions)
    additional_groups = {}
    for key in ("day", "size_btc", "london_hour", "new_york_hour", "tokyo_hour"):
        values = defaultdict(list)
        for row in predictions:
            values[row[key]].append(row)
        additional_groups[key] = {
            value: {
                "orders": len(rows), "full_fills": sum(row["accepted"] for row in rows),
                "neural_confident_false_accepts": sum(row["score"] >= MIN_CONFIDENCE and not row["accepted"] for row in rows),
                "quote_rule_false_accepts": sum(row["rule_accepts"] and not row["accepted"] for row in rows),
            } for value, rows in sorted(values.items())
        }
    costs = sorted(row["cost_bps"] for row in predictions if row["cost_bps"] is not None)
    return {
        "orders": len(validation), "full_fills": sum(row["accepted"] for row in validation),
        "outcomes": dict(outcomes),
        "neural": {
            **grade_examples(network, cases),
            "predicted_fills_at_half": sum(row["score"] >= 0.5 for row in predictions),
            "false_accepts_at_half": sum(row["score"] >= 0.5 and not row["accepted"] for row in predictions),
            "confident_predicted_fills": sum(row["score"] >= MIN_CONFIDENCE for row in predictions),
            "confidence_threshold": MIN_CONFIDENCE,
        },
        "quote_rule": {
            "predicted_fills": sum(row["rule_accepts"] for row in predictions),
            "correct": sum(row["rule_accepts"] == row["accepted"] for row in predictions),
            "false_accepts": sum(row["rule_accepts"] and not row["accepted"] for row in predictions),
        },
        "calibration": calibration, "by_date_size_and_hour": additional_groups,
        "simulated_execution_cost_bps": {
            "filled_or_partial_orders": len(costs),
            "mean": sum(costs) / len(costs) if costs else None,
            "p50": costs[len(costs) // 2] if costs else None,
            "p95": costs[int((len(costs) - 1) * 0.95)] if costs else None,
        },
    }


def train(features_path, quote_paths):
    histories = read_snapshots(quote_paths)
    by_split = defaultdict(list)
    with features_path.open(encoding="utf-8", newline="") as stream:
        for split, row in examples(stream, histories):
            by_split[split].append(row)
    fit, validation = by_split["fit"], by_split["validation"]
    if not validation or {row["accepted"] for row in fit} != {True, False}:
        raise ValueError("Both outcome classes and a later validation sample are required")
    network = AdmissionNetwork(feature_count=len(FEATURES))
    network.train([(row["features"], row["accepted"]) for row in fit], epochs=EPOCHS, step=STEP)
    return {
        "format_version": 1, "kind": "btc_usd_paper_full_fill_classifier", "features": FEATURES,
        "hidden_weights": network.hidden_weights, "output_weights": network.output_weights,
        "training": {"fit_quote_minutes": len(fit) // len(SIZES), "fit_orders": len(fit),
                     "fit_full_fills": sum(row["accepted"] for row in fit),
                     "fit_days": sorted({row["day"] for row in fit}),
                     "validation_quote_minutes": len(validation) // len(SIZES),
                     "validation_from_utc": VALIDATION_FROM.isoformat(),
                     "final_test_from_utc": FINAL_TEST_FROM.isoformat(),
                     "epochs": EPOCHS, "step": STEP, "seed": 42},
        "simulation": {"order_sizes_btc": [str(size) for size in SIZES], "latency_us": POLICY.latency_us,
                       "decision_offset_us": DECISION_OFFSET, "fee_rate": str(POLICY.fee_rate),
                       "max_quote_age_us": POLICY.max_quote_age_us, "spread_limit_bps": str(POLICY.max_spread_bps),
                       "venue_gap_limit_bps": str(POLICY.max_venue_gap_bps)},
        "validation": evaluate(network, fit, validation),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = train(args.features, args.quotes)
    with args.output.open("x", encoding="utf-8") as destination:
        json.dump(result, destination, indent=2, allow_nan=False)
        destination.write("\n")


if __name__ == "__main__":
    main()
