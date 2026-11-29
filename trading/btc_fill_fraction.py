"""Learn the fraction of a hypothetical BTC/USD order that fills at the best quote."""
import argparse
from collections import defaultdict
import csv
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

from .btc_execution_learner import DECISION_OFFSET, FEATURES, POLICY, SECOND, VENUES, order_features, read_snapshots
from .execution_checks import D, paper_fill
from .market_learner import AdmissionNetwork
from .pretraining import data_split

SIZES = (D("0.001"), D("0.005"), D("0.01"))
DELAYS_US = (50_000, 250_000, 1_500_000)
INSTANT_RULE = replace(POLICY, latency_us=0)
DELAY_POLICIES = tuple(replace(POLICY, latency_us=delay) for delay in DELAYS_US)
FRACTION_FEATURES = (*FEATURES, "assumed_delay_seconds", "decision_time_rule_fraction")
EPOCHS = 5
STEP = 0.015


def fill_detail(result, size, book, side):
    filled = result.get("filled_quantity", D(0))
    price = result.get("price")
    fee = result.get("fee_usd", D(0))
    cost_bps = None
    if filled:
        sign = 1 if side == "buy" else -1
        cost_bps = float(10_000 * (sign * (price / book.midpoint - 1) + fee / (book.midpoint * filled)))
    status = result["status"]
    reason = result.get("reason") if status == "sit_out" else (
        "insufficient_displayed_size" if status == "partial" else None
    )
    return {
        "filled_btc": str(filled), "unfilled_btc": str(size - filled),
        "fill_fraction": float(filled / size), "price_usd": str(price) if price is not None else None,
        "fee_usd": str(fee), "cost_bps": cost_bps, "status": status, "unfilled_reason": reason,
    }


def outcomes(stream, histories):
    seen = set()
    for row in csv.DictReader(stream):
        minute = datetime.fromisoformat(row["available_at_utc"])
        venue = row["venue"]
        split = data_split(minute.date())
        if split == "final_test":
            raise ValueError("Final-test features are reserved")
        key = venue, minute
        if (venue not in VENUES or key in seen or split != row["split"]
                or minute.utcoffset() != timezone.utc.utcoffset(None) or minute.second or minute.microsecond):
            raise ValueError("Expected a unique, supported UTC venue minute in its chronological split")
        seen.add(key)
        if minute.hour == 0 and minute.minute == 0:
            continue  # A final archive minute can close after the sampled day.
        seconds = int(minute.timestamp())
        at = seconds * SECOND + DECISION_OFFSET
        primary = histories[split, venue]
        peer = histories[split, VENUES[1 - VENUES.index(venue)]]
        book, reference = primary.at(at), peer.at(at)
        for index, size in enumerate(SIZES):
            side = "buy" if (seconds // 60 + index + VENUES.index(venue)) % 2 == 0 else "sell"
            market = order_features(row, book, reference, at, side, size)
            instant = paper_fill(primary, peer, at_us=at, side=side, quantity=size, policy=INSTANT_RULE)
            rule_fraction = float(instant.get("filled_quantity", D(0)) / size)
            allowed = instant["status"] != "sit_out"
            for policy in DELAY_POLICIES:
                actual = paper_fill(primary, peer, at_us=at, side=side, quantity=size, policy=policy)
                yield split, {
                    "at_utc": datetime.fromtimestamp(at / SECOND, timezone.utc).isoformat(),
                    "venue": venue, "side": side, "order_btc": str(size), "latency_ms": policy.latency_us // 1000,
                    "volatility": row["volatility"], **fill_detail(actual, size, book, side),
                    "rule_fraction": rule_fraction, "allowed_at_decision": allowed,
                    "features": market + (policy.latency_us / SECOND, rule_fraction),
                }


def summarize(groups):
    return {
        key: {
            "orders": len(rows),
            "actual_mean_fill_fraction": sum(row["fill_fraction"] for row in rows) / len(rows),
            "model_mean_absolute_error": sum(abs(row["predicted_fraction"] - row["fill_fraction"]) for row in rows) / len(rows),
            "rule_mean_absolute_error": sum(abs(row["rule_fraction"] - row["fill_fraction"]) for row in rows) / len(rows),
            "model_full_predictions": sum(row["predicted_fraction"] >= 0.99 for row in rows),
            "rule_full_predictions": sum(row["rule_fraction"] >= 0.99 for row in rows),
            "model_false_full_predictions": sum(row["predicted_fraction"] >= 0.99 > row["fill_fraction"] for row in rows),
            "rule_false_full_predictions": sum(row["rule_fraction"] >= 0.99 > row["fill_fraction"] for row in rows),
        } for key, rows in sorted(groups.items())
    }


def evaluate(network, rows):
    groups = defaultdict(list)
    for row in rows:
        features = row.pop("features")
        row["predicted_fraction"] = (network.forward(features)[2] if row["allowed_at_decision"] else 0.0)
        for label in ("overall", *(f"{key}={row[key]}" for key in ("status", "venue", "latency_ms", "order_btc", "volatility"))):
            groups[label].append(row)
    return summarize(groups)


def train(features, quote_paths, model_output, validation_output):
    last_second = (DECISION_OFFSET + max(DELAYS_US)) // SECOND
    histories = read_snapshots(quote_paths, last_second=last_second)
    fitting = []
    fit_orders = 0
    validation = []
    with features.open(encoding="utf-8", newline="") as source:
        for split, row in outcomes(source, histories):
            if split == "fit":
                fit_orders += 1
                if row["allowed_at_decision"]:
                    fitting.append((row["features"], row["fill_fraction"]))
            else:
                validation.append(row)
    if len({target for _, target in fitting}) < 3 or not validation:
        raise ValueError("Expected varied fill outcomes and chronological validation rows")
    network = AdmissionNetwork(feature_count=len(FRACTION_FEATURES))
    network.train(fitting, epochs=EPOCHS, step=STEP)
    report = {
        "format_version": 1, "kind": "btc_usd_best_quote_fill_fraction", "features": FRACTION_FEATURES,
        "hidden_weights": network.hidden_weights, "output_weights": network.output_weights,
        "training": {"simulated_orders": fit_orders, "fitted_examples": len(fitting), "epochs": EPOCHS,
                     "step": STEP, "seed": 42},
        "simulation": {"order_sizes_btc": [str(size) for size in SIZES], "delays_us": DELAYS_US,
                       "fee_rate": str(POLICY.fee_rate), "max_quote_age_us": POLICY.max_quote_age_us,
                       "spread_limit_bps": str(POLICY.max_spread_bps), "venue_gap_limit_bps": str(POLICY.max_venue_gap_bps),
                       "final_test_period_scored": False},
        "validation": evaluate(network, validation),
    }
    with validation_output.open("x", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=list(validation[0]))
        writer.writeheader()
        writer.writerows(validation)
    with model_output.open("x", encoding="utf-8") as target:
        json.dump(report, target, indent=2, allow_nan=False)
        target.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--model-output", type=Path, required=True)
    parser.add_argument("--validation-output", type=Path, required=True)
    args = parser.parse_args()
    train(args.features, args.quotes, args.model_output, args.validation_output)


if __name__ == "__main__":
    main()
