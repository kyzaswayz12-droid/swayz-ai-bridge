"""Train a paper-order classifier on time-ordered historical quote replays."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .engine import Instrument, Market, RiskLimits
from .market_learner import AdmissionNetwork, grade_examples
from .market_replay import OrderObservation, replay
from .quote_policy import QuotePolicy
from .risk import PortfolioRisk


D = Decimal
LIMITS = RiskLimits()
QUOTE_POLICY = QuotePolicy()
RISK = PortfolioRisk()
FEATURE_NAMES = (
    "is_buy", "spread_vs_limit", "quote_age_vs_limit", "order_notional_vs_limit",
    "resulting_position_vs_limit", "resulting_exposure_vs_limit", "daily_loss_vs_limit",
    "drawdown_vs_limit", "cash_vs_buy_notional",
)
REPORT_ZONES = ("UTC", "Europe/London", "America/New_York", "Asia/Tokyo")


def replay_features(observed):
    quote, order = observed.quote, observed.order
    buying = order.side == "buy"
    price = quote.ask if buying else quote.bid
    notional = price * order.quantity
    resulting_position = observed.position + (order.quantity if buying else -order.quantity)
    resulting_exposure = observed.gross_exposure + (notional if buying else D(0))
    equity = max(D("0.01"), observed.equity)
    opening = max(D("0.01"), observed.day_start_equity)
    peak = observed.peak_equity
    features = (
        buying,
        (quote.ask - quote.bid) / quote.ask / QUOTE_POLICY.max_spread_fraction,
        (observed.at.timestamp() - quote.timestamp) / LIMITS.max_quote_age_seconds,
        notional / LIMITS.max_order_notional,
        resulting_position * price / LIMITS.max_position_notional,
        resulting_exposure / (equity * RISK.max_gross_exposure_fraction),
        (opening - observed.equity) / (opening * RISK.max_daily_loss_fraction),
        (peak - observed.equity) / (peak * RISK.max_drawdown_fraction),
        observed.cash / notional if buying else D(1),
    )
    # Bound extreme order ratios and long quote gaps before SGD.
    return tuple(float(max(-4, min(4, value))) for value in features)


@dataclass(frozen=True)
class ReplayDataset:
    report: dict
    observations: list[OrderObservation]

    def examples(self):
        return [(replay_features(order), order.filled) for order in self.observations if order.quote]


def collect_dataset(quote_path, order_path, instrument):
    observations = []
    with quote_path.open(encoding="utf-8-sig", newline="") as quotes:
        with order_path.open(encoding="utf-8-sig", newline="") as orders:
            report = replay(quotes, orders, instrument=instrument, continuous=True, on_order=observations.append)
    return ReplayDataset(report, observations)


def evaluate_local_hours(network, dataset):
    result = {}
    for zone_name in REPORT_ZONES:
        zone = ZoneInfo(zone_name)
        hours = defaultdict(list)
        for order in dataset.observations:
            if order.quote:
                hour = order.at.astimezone(zone).strftime("%H:00 %z")
                hours[hour].append((replay_features(order), order.filled))
        result[zone_name] = {hour: grade_examples(network, examples) for hour, examples in sorted(hours.items())}
    return result


def train_from_replays(training, held_out):
    if training.report["ended_at_utc"] >= held_out.report["started_at_utc"]:
        raise ValueError("Training replay must end before the held-out replay starts")

    training_examples = training.examples()
    test_examples = held_out.examples()
    if {filled for _, filled in training_examples} != {True, False}:
        raise ValueError("Training replay must have both filled and rejected orders with observed quotes")
    if not test_examples:
        raise ValueError("Held-out replay has no orders with observed quotes")

    network = AdmissionNetwork(feature_count=len(FEATURE_NAMES))
    before_training = grade_examples(network, test_examples)
    network.train(training_examples)
    report = {
        "features": FEATURE_NAMES,
        "training_examples": len(training_examples),
        "training_ended_at_utc": training.report["ended_at_utc"],
        "held_out_started_at_utc": held_out.report["started_at_utc"],
        "orders_with_no_quote_excluded": {
            "training": len(training.observations) - len(training_examples),
            "held_out": len(held_out.observations) - len(test_examples),
        },
        "untrained_baseline": before_training,
        "held_out": grade_examples(network, test_examples),
        "held_out_local_hours": evaluate_local_hours(network, held_out),
    }
    return network, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("train-quotes", "train-orders", "test-quotes", "test-orders"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--symbol", default="BTC/USD")
    parser.add_argument("--save-model", type=Path, help="Write weights and evaluation to a new JSON file")
    args = parser.parse_args()

    instrument = Instrument(args.symbol, Market.CRYPTO, "USD")
    try:
        training = collect_dataset(args.train_quotes, args.train_orders, instrument)
        held_out = collect_dataset(args.test_quotes, args.test_orders, instrument)
        network, report = train_from_replays(training, held_out)
        if args.save_model is not None:
            with args.save_model.open("x", encoding="utf-8") as model:
                json.dump({"format_version": 1, "type": "replay_admission_network",
                           "hidden_weights": network.hidden_weights, "output_weights": network.output_weights,
                           "evaluation": report}, model, default=str, indent=2)
                model.write("\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, default=str, indent=2))


if __name__ == "__main__":
    main()
