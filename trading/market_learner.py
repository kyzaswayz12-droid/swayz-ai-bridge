"""Offline neural-network exercise using Swayz paper-order outcomes as labels."""
import argparse
from dataclasses import dataclass
from decimal import Decimal
import json
from math import exp
from pathlib import Path
from random import Random

from .atomic_executor import AtomicPaperExecutor
from .engine import Instrument, Market, Order, Quote, RiskLimits
from .quote_policy import QuotePolicy
from .risk import PortfolioRisk
from .transactional_ledger import LedgerFill, TransactionalPaperLedger


D = Decimal
INSTRUMENT = Instrument("SIM/USD", Market.EQUITY, "USD")
RISK = PortfolioRisk()
ORDER_LIMITS = RiskLimits()
QUOTE_POLICY = QuotePolicy()
EQUITY = D("10000")
FEE = D("0.001")
NOW = 100.0
MIN_CONFIDENCE = 0.80


@dataclass(frozen=True)
class Exercise:
    side: str
    quantity: Decimal
    quote: Quote
    holding: Decimal
    gross_exposure: Decimal
    kill_switch: bool

    def features(self):
        buying = self.side == "buy"
        price = self.quote.ask if buying else self.quote.bid
        post_order_quantity = self.holding + (self.quantity if buying else -self.quantity)
        post_order_exposure = self.gross_exposure + (price * self.quantity if buying else D(0))
        return (
            float(buying),
            float((self.quote.ask - self.quote.bid) / self.quote.ask / QUOTE_POLICY.max_spread_fraction),
            (NOW - self.quote.timestamp) / QUOTE_POLICY.max_age_seconds,
            float(price * self.quantity / ORDER_LIMITS.max_order_notional),
            float(post_order_quantity * price / ORDER_LIMITS.max_position_notional),
            float(post_order_exposure / (EQUITY * RISK.max_gross_exposure_fraction)),
            float(self.kill_switch),
        )


def paper_outcome(exercise):
    ledger = TransactionalPaperLedger(":memory:")
    try:
        ledger.deposit_opening_cash("USD", EQUITY)
        if exercise.holding:
            ledger.execute(LedgerFill("seed", INSTRUMENT.symbol, "buy", exercise.holding,
                                     exercise.quote.bid, D(0)), "USD")
        executor = AtomicPaperExecutor(ledger, RISK, ORDER_LIMITS)
        try:
            fill = executor.submit(
                Order("lesson", INSTRUMENT, exercise.side, exercise.quantity),
                exercise.quote, NOW, day_start_equity=EQUITY, equity=EQUITY,
                peak_equity=EQUITY, gross_exposure=exercise.gross_exposure,
                kill_switch=exercise.kill_switch, fee_rate=FEE,
            )
        except ValueError as error:
            return False, str(error)
        return True, f"Simulated {fill.side} at {fill.price} with fee {fill.fee}"
    finally:
        ledger.close()


def generate_exercises(seed, count, *, ask_low, ask_high):
    rng = Random(seed)
    for _ in range(count):
        ask = D(rng.randint(ask_low, ask_high))
        spread = ask * D(rng.randint(1, 60)) / D(5000)
        holding = D(rng.randint(3, 14))
        yield Exercise(
            rng.choice(("buy", "sell")), D(rng.randint(1, 12)),
            Quote(ask - spread, ask, NOW - rng.randint(0, 12)),
            holding, holding * ask + D(rng.randint(0, 3700)), rng.random() < 0.08,
        )


class AdmissionNetwork:
    """A small one-hidden-layer classifier. Outputs are for study only."""

    def __init__(self, *, seed=42, feature_count=7, hidden_units=16):
        rng = Random(seed)
        self.hidden_weights = [
            [rng.uniform(-0.5, 0.5) for _ in range(feature_count + 1)]
            for _ in range(hidden_units)
        ]
        self.output_weights = [rng.uniform(-0.5, 0.5) for _ in range(hidden_units + 1)]

    def forward(self, features):
        inputs = (1.0, *features)
        preactivations = [sum(w * x for w, x in zip(row, inputs)) for row in self.hidden_weights]
        hidden = (1.0, *(max(0.0, value) for value in preactivations))
        score = sum(w * x for w, x in zip(self.output_weights, hidden))
        probability = 1 / (1 + exp(-max(-40.0, min(40.0, score))))
        return inputs, hidden, probability

    def train(self, examples, *, epochs=35, step=0.035):
        examples = list(examples)
        rng = Random(43)
        for _ in range(epochs):
            rng.shuffle(examples)
            for features, accepted in examples:
                inputs, hidden, probability = self.forward(features)
                error = probability - int(accepted)
                for row, value, weight in zip(self.hidden_weights, hidden[1:], self.output_weights[1:]):
                    if value > 0:
                        for index, feature in enumerate(inputs):
                            row[index] -= step * error * weight * feature
                for index, value in enumerate(hidden):
                    self.output_weights[index] -= step * error * value

    def assess(self, features):
        _, _, score = self.forward(features)
        prediction = score >= 0.5 if max(score, 1 - score) >= MIN_CONFIDENCE else None
        return prediction, score


def grade_examples(network, examples):
    metrics = dict(exercises=0, model_correct=0, rejected_by_simulator=0,
                   abstained=0, confident_errors=0, confident_false_accepts=0)
    for features, accepted in examples:
        prediction, score = network.assess(features)
        metrics["exercises"] += 1
        metrics["rejected_by_simulator"] += not accepted
        metrics["model_correct"] += (score >= 0.5) == accepted
        if prediction is None:
            metrics["abstained"] += 1
        elif prediction != accepted:
            metrics["confident_errors"] += 1
            metrics["confident_false_accepts"] += prediction
    return metrics


def grade(network, exercises):
    return grade_examples(network, ((exercise.features(), paper_outcome(exercise)[0]) for exercise in exercises))


def boundary_exercises():
    """Fixed lessons for rules that must never depend on the learner."""
    quote = Quote(D("99.50"), D("100"), NOW)
    return (
        Exercise("buy", D(1), quote, D(4), D(0), True),
        Exercise("buy", D(1), Quote(quote.bid, quote.ask, NOW - 11), D(4), D(0), False),
        Exercise("buy", D(1), Quote(D("98"), quote.ask, NOW), D(4), D(0), False),
        Exercise("sell", D(5), quote, D(4), D(0), False),
        Exercise("buy", D(1), quote, D(4), D("4900.01"), False),
        Exercise("buy", D(1), quote, D(4), D("4900"), False),
        Exercise("sell", D(1), quote, D(4), D(0), False),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", type=Path, help="Save the trained weights and evaluation to a new JSON file")
    args = parser.parse_args()
    training = [(exercise.features(), paper_outcome(exercise)[0])
                for exercise in generate_exercises(42, 1200, ask_low=65, ask_high=130)]
    held_out = list(generate_exercises(44, 400, ask_low=110, ask_high=155))
    network = AdmissionNetwork()
    before_training = grade(network, held_out)
    network.train(training)
    report = {
        "training_examples": len(training),
        "confidence_threshold": MIN_CONFIDENCE,
        "untrained_baseline": before_training,
        "held_out": grade(network, held_out),
        "boundary_lessons": [
            {"expected": explanation, "model_accept_probability": round(network.forward(exercise.features())[2], 4),
             "simulator_accepted": accepted}
            for exercise in boundary_exercises()
            for accepted, explanation in (paper_outcome(exercise),)
        ],
    }
    if args.save is not None:
        with args.save.open("x", encoding="utf-8") as destination:
            json.dump({
                "format_version": 1, "hidden_weights": network.hidden_weights,
                "output_weights": network.output_weights, "evaluation": report,
            }, destination, indent=2)
            destination.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
