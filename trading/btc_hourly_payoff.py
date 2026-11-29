"""Estimate one-hour BTC/USD net payoff for independent paper opportunities."""
import argparse
from collections import defaultdict
from datetime import date
import json
from pathlib import Path
from statistics import mean, pstdev

from .btc_hourly_model import FEATURES, fit, policy_summary, probability, read_development, standardize

STEPS = 160
LEARNING_RATE = 0.08
REGULARIZATION = 0.1
PROBABILITY_THRESHOLD = 0.5
NET_THRESHOLD_BPS = 0.0
FORWARD_CHECK_FROM = date(2026, 6, 1).isoformat()


def fit_payoff(rows, probability_model):
    complete = [row for row in rows if row["status"] == "closed"]
    if not complete:
        raise ValueError("Fitting needs completed outcomes")
    returns = [row["net_bps"] for row in complete]
    center, scale = mean(returns), pstdev(returns) or 1.0
    examples = [
        (standardize(row["features"], probability_model["centers"], probability_model["scales"]),
         (row["net_bps"] - center) / scale)
        for row in complete
    ]
    weights = [0.0] * (len(FEATURES) + 1)
    for _ in range(STEPS):
        gradient = [0.0] * len(weights)
        for features, target in examples:
            error = sum(w * x for w, x in zip(weights, features)) - target
            for index, value in enumerate(features):
                gradient[index] += error * value
        for index, slope in enumerate(gradient):
            penalty = REGULARIZATION * weights[index] if index else 0.0
            weights[index] -= LEARNING_RATE * (slope / len(examples) + penalty)
    return {"weights": weights, "target_center_bps": center, "target_scale_bps": scale,
            "fit_completed": len(complete), "l2_penalty": REGULARIZATION}


def expected_payoff(model, preprocessing, raw):
    values = standardize(raw, preprocessing["centers"], preprocessing["scales"])
    return model["target_center_bps"] + model["target_scale_bps"] * sum(
        weight * value for weight, value in zip(model["weights"], values)
    )


def score_policies(rows, payoff_model, probability_model):
    grouped = defaultdict(list)
    for row in rows:
        scored = {**row, "probability": probability(probability_model, row["features"]),
                  "payoff_bps": expected_payoff(payoff_model, probability_model, row["features"])}
        for group in ("overall", f"date={row['day']}", f"venue={row['venue']}"):
            grouped[group].append(scored)
    report = {}
    for key, sample in sorted(grouped.items()):
        complete = [row for row in sample if row["status"] == "closed"]
        report[key] = {
            "candidates": len(sample), "completed_labels": len(complete),
            "payoff_mae_bps": mean(abs(r["payoff_bps"] - r["net_bps"]) for r in complete) if complete else None,
            "fit_mean_mae_bps": mean(abs(payoff_model["target_center_bps"] - r["net_bps"]) for r in complete)
            if complete else None,
            "payoff": policy_summary(sample, lambda r: r["payoff_bps"] > NET_THRESHOLD_BPS),
            "probability": policy_summary(sample, lambda r: r["probability"] >= PROBABILITY_THRESHOLD),
            "momentum": policy_summary(sample, lambda r: r["momentum"]),
            "sit_out": policy_summary(sample, lambda r: False),
        }
    return report


def experiment(splits):
    development_fit = splits["fit"]
    main_validation = splits["validation"]
    if not development_fit or not main_validation:
        raise ValueError("Expected earlier fitting and later validation rows")
    probability_model = fit(development_fit)
    payoff_model = fit_payoff(development_fit, probability_model)
    fit_days = sorted({row["day"] for row in development_fit})
    earlier = [row for row in development_fit if row["day"] < FORWARD_CHECK_FROM]
    june_check = [row for row in development_fit if row["day"] >= FORWARD_CHECK_FROM]
    extra = None
    if earlier and june_check:
        earlier_probability = fit(earlier)
        earlier_payoff = fit_payoff(earlier, earlier_probability)
        extra = {"fit_completed": earlier_payoff["fit_completed"],
                 "fit_days": sorted({row["day"] for row in earlier}),
                 "results": score_policies(june_check, earlier_payoff, earlier_probability)}
    return {
        "format_version": 1, "kind": "btc_usd_one_hour_net_payoff_ridge",
        "fit_days": fit_days, "net_threshold_bps": NET_THRESHOLD_BPS,
        "probability_threshold": PROBABILITY_THRESHOLD, "payoff_model": payoff_model,
        "probability_model": probability_model,
        "july_august_validation": score_policies(main_validation, payoff_model, probability_model),
        "earlier_forward_check": extra,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.dataset.open(encoding="utf-8", newline="") as stream:
        result = experiment(read_development(stream))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
