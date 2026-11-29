"""Compare a frozen BTC/USD fill learner and quote rule on new stress cases."""
import argparse
from collections import defaultdict
import csv
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from .btc_execution_learner import DECISION_OFFSET, FEATURES, POLICY, SECOND, SIZES, VENUES, order_features
from .execution_checks import history_from_snapshots, paper_fill
from .market_learner import AdmissionNetwork, MIN_CONFIDENCE
from .pretraining import FINAL_TEST_FROM

OFFSETS = (7, 17, 27, 37, 47, 57)
DECISION_RULE = replace(POLICY, latency_us=0)


def load_cohort(features, model, cohort):
    fit_days = set(model["training"]["fit_days"])
    validation_days = set(model["validation"]["by_date_size_and_hour"]["day"])
    windows = []
    seen = set()
    with features.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            at = datetime.fromisoformat(row["available_at_utc"])
            day = at.date().isoformat()
            key = row["venue"], at
            if (at.utcoffset() != timezone.utc.utcoffset(None) or at.second or at.microsecond
                    or key in seen or row["venue"] not in VENUES or at.date() >= FINAL_TEST_FROM):
                raise ValueError("Invalid venue minute or reserved period in stress inputs")
            seen.add(key)
            # A minute closing at midnight can come from the previous archive.
            # These intraminute probes would require a continuous next-day feed.
            if at.hour == 0 and at.minute == 0:
                continue
            if cohort == "new_dates" and day not in fit_days | validation_days:
                windows.append((at, row))
            elif cohort == "new_seconds" and row["split"] == "validation" and day in validation_days:
                windows.append((at, row))
    if not windows:
        raise ValueError("No eligible new quote windows")
    return windows


def histories_for(windows, quote_paths):
    minutes = {int(at.timestamp()) // 60 for at, _ in windows}
    allowed_seconds = {offset + delta for offset in OFFSETS for delta in (-2, -1, 0, 1)}
    snapshots = []
    for path in quote_paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if row["split"] == "held_out":
                    continue
                second = int(row["available_at_us"]) // SECOND
                if second % 60 in allowed_seconds and second // 60 in minutes:
                    snapshots.append(row)
    return {venue: history_from_snapshots(snapshots, venue) for venue in VENUES}


def category(outcome):
    if outcome["status"] != "sit_out":
        return outcome["status"]
    reason = outcome["reason"]
    if "stale_" in reason:
        return "stale_quote"
    if "missing_" in reason:
        return "missing_quote"
    return reason


def measure(network, windows, histories):
    groups = defaultdict(lambda: defaultdict(int))
    for at_minute, row in windows:
        venue = row["venue"]
        primary = histories[venue]
        peer = histories[VENUES[1 - VENUES.index(venue)]]
        minute = int(at_minute.timestamp())
        for index, offset in enumerate(OFFSETS):
            at = (minute + offset) * SECOND + DECISION_OFFSET
            book, reference = primary.at(at), peer.at(at)
            for size_index, size in enumerate(SIZES):
                side = "buy" if (minute // 60 + index + size_index + VENUES.index(venue)) % 2 == 0 else "sell"
                features = order_features(row, book, reference, at, side, size)
                score = network.forward(features)[2]
                rule = paper_fill(primary, peer, at_us=at, side=side, quantity=size, policy=DECISION_RULE)
                actual = paper_fill(primary, peer, at_us=at, side=side, quantity=size)
                filled = actual["status"] == "filled"
                rule_fill = rule["status"] == "filled"
                neural_fill = score >= 0.5
                confident = max(score, 1 - score) >= MIN_CONFIDENCE
                regime = category(actual)
                for key in ("overall", f"outcome={regime}", f"venue={venue}",
                            f"day={at_minute.date().isoformat()}", f"size={size}"):
                    group = groups[key]
                    group["orders"] += 1
                    group["actual_full_fills"] += filled
                    group["neural_correct"] += neural_fill == filled
                    group["rule_correct"] += rule_fill == filled
                    group["neural_false_full_fills"] += neural_fill and not filled
                    group["rule_false_full_fills"] += rule_fill and not filled
                    group["neural_deferred"] += not confident
                    group["neural_confident_false_full_fills"] += confident and neural_fill and not filled
    return {label: dict(metrics) for label, metrics in sorted(groups.items())}


def compare(model_path, features, quote_paths, cohort):
    frozen = model_path.read_bytes()
    model = json.loads(frozen)
    if (model.get("kind") != "btc_usd_paper_full_fill_classifier" or tuple(model.get("features", ())) != FEATURES
            or model["simulation"]["latency_us"] != POLICY.latency_us
            or model["simulation"]["fee_rate"] != str(POLICY.fee_rate)):
        raise ValueError("The frozen classifier does not match this execution simulation")
    network = AdmissionNetwork(feature_count=len(FEATURES))
    network.hidden_weights = model["hidden_weights"]
    network.output_weights = model["output_weights"]
    windows = load_cohort(features, model, cohort)
    return {
        "cohort": cohort, "frozen_model_sha256": hashlib.sha256(frozen).hexdigest(),
        "seconds_in_each_minute": OFFSETS, "quote_minutes": len(windows),
        "order_sizes_btc": [str(size) for size in SIZES], "latency_us": POLICY.latency_us,
        "groups": measure(network, windows, histories_for(windows, quote_paths)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", choices=("new_dates", "new_seconds"), required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.model, args.features, args.quotes, args.cohort)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
