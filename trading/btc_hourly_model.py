"""Fit a fixed BTC/USD one-hour paper decision baseline on development dates."""
import argparse
from collections import defaultdict
import csv
from datetime import datetime, timezone
import json
from math import exp, isfinite, log1p
from pathlib import Path
from statistics import mean, pstdev

from .btc_hourly_decisions import MOMENTUM_BPS
from .pretraining import FINAL_TEST_FROM, VALIDATION_FROM, data_split

FEATURES = (
    "return_15m_bps", "realized_volatility_15m_bps", "spread_bps",
    "log_traded_btc_last_minute", "weekend", "coinbase",
)
THRESHOLD = 0.5
STEPS = 120
LEARNING_RATE = 0.3
REGULARIZATION = 0.01


def decision_features(row):
    volume = float(row["traded_btc_last_minute"])
    values = (float(row["return_15m_bps"]), float(row["realized_volatility_15m_bps"]),
              float(row["spread_bps"]), volume)
    if not all(isfinite(value) for value in values) or any(value < 0 for value in values[1:]):
        raise ValueError("Invalid decision-time market features")
    return (*values[:3], log1p(volume), float(row["utc_day_type"] == "weekend"), float(row["venue"] == "coinbase"))


def read_development(stream):
    splits = defaultdict(list)
    seen = set()
    for row in csv.DictReader(stream):
        at = datetime.fromisoformat(row["available_at_utc"])
        split = data_split(at.date())
        if split == "final_test":
            raise ValueError("Final test period is reserved")
        key = row["venue"], at
        if (at.utcoffset() != timezone.utc.utcoffset(None) or row["split"] != split
                or key in seen or row["venue"] not in {"coinbase", "kraken"}
                or row["status"] not in {"closed", "entry_unfilled", "exit_unfilled", "outside_sample_day"}):
            raise ValueError("Invalid or duplicated development row")
        seen.add(key)
        if row["status"] == "outside_sample_day":
            continue  # Available session horizon is known at entry.
        status = row["status"]
        if status == "closed":
            target = int(row["covers_costs"])
            returns = float(row["net_return_bps"])
            if not isfinite(returns) or target != int(returns > 0):
                raise ValueError("Completed label and net return disagree")
        else:
            target = returns = None
        splits[split].append({
            "day": at.date().isoformat(), "venue": row["venue"], "features": decision_features(row),
            "status": status, "target": target, "net_bps": returns,
            "momentum": float(row["return_15m_bps"]) >= float(MOMENTUM_BPS),
        })
    return splits


def sigmoid(value):
    return 1 / (1 + exp(-max(-40.0, min(40.0, value))))


def standardize(raw, centers, scales):
    return (1.0, *(max(-8.0, min(8.0, (value - center) / scale))
                   for value, center, scale in zip(raw, centers, scales)))


def fit(rows):
    closed = [row for row in rows if row["status"] == "closed"]
    if {row["target"] for row in closed} != {0, 1}:
        raise ValueError("Fitting needs both completed label outcomes")
    columns = list(zip(*(row["features"] for row in closed)))
    centers = [mean(column) for column in columns]
    scales = [pstdev(column) or 1.0 for column in columns]
    examples = [(standardize(row["features"], centers, scales), row["target"]) for row in closed]
    weights = [0.0] * (len(FEATURES) + 1)
    for _ in range(STEPS):
        gradient = [0.0] * len(weights)
        for features, target in examples:
            error = sigmoid(sum(weight * value for weight, value in zip(weights, features))) - target
            for index, value in enumerate(features):
                gradient[index] += error * value
        for index, slope in enumerate(gradient):
            penalty = REGULARIZATION * weights[index] if index else 0.0
            weights[index] -= LEARNING_RATE * (slope / len(examples) + penalty)
    return {
        "features": FEATURES, "centers": centers, "scales": scales, "weights": weights,
        "completed_fit_labels": len(closed), "positive_fit_fraction": mean(row["target"] for row in closed),
        "training_steps": STEPS, "l2_penalty": REGULARIZATION,
    }


def probability(model, raw):
    features = standardize(raw, model["centers"], model["scales"])
    return sigmoid(sum(weight * value for weight, value in zip(model["weights"], features)))


def policy_summary(rows, selects):
    selected = [row for row in rows if selects(row)]
    completed = [row["net_bps"] for row in selected if row["status"] == "closed"]
    observed = sum(row["status"] == "closed" for row in rows)
    return {
        "signals": len(selected), "closed": len(completed),
        "entry_unfilled": sum(row["status"] == "entry_unfilled" for row in selected),
        "unresolved_exit": sum(row["status"] == "exit_unfilled" for row in selected),
        "profitable_completed": sum(value > 0 for value in completed),
        "mean_completed_net_bps": mean(completed) if completed else None,
        "mean_net_bps_per_observed_opportunity": sum(completed) / observed if observed else None,
    }


def evaluate(model, rows):
    grouped = defaultdict(list)
    for row in rows:
        scored = {**row, "probability": probability(model, row["features"])}
        for group in ("overall", f"day={row['day']}", f"venue={row['venue']}"):
            grouped[group].append(scored)
    result = {}
    for name, sample in sorted(grouped.items()):
        observed = [row for row in sample if row["status"] == "closed"]
        prevalence = model["positive_fit_fraction"]
        result[name] = {
            "candidate_opportunities": len(sample), "completed_outcomes": len(observed),
            "model_brier_score": mean((row["probability"] - row["target"]) ** 2 for row in observed)
            if observed else None,
            "base_rate_brier_score": mean((prevalence - row["target"]) ** 2 for row in observed)
            if observed else None,
            "candidate_max_probability": max(row["probability"] for row in sample),
            "threshold": THRESHOLD,
            "model": policy_summary(sample, lambda row: row["probability"] >= THRESHOLD),
            "momentum": policy_summary(sample, lambda row: row["momentum"]),
            "sit_out": policy_summary(sample, lambda row: False),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.dataset.open(encoding="utf-8", newline="") as stream:
        splits = read_development(stream)
    if not splits["validation"]:
        parser.error("A chronological validation sample is required")
    model = fit(splits["fit"])
    artifact = {
        "kind": "btc_usd_one_hour_long_logistic", "format_version": 1,
        "validation_from_utc": VALIDATION_FROM.isoformat(), "final_test_from_utc": FINAL_TEST_FROM.isoformat(),
        "model": model, "validation": evaluate(model, splits["validation"]),
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(artifact, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
