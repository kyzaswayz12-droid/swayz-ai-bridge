"""Learn comparable after-cost payoffs for entering now or waiting for a dip."""
import argparse
import json
from pathlib import Path
from statistics import mean

from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from .btc_style_research import HOUR, read_candles
from .btc_swing_context_experiment import SIT_OUT
from .btc_swing_hybrid import FEATURES, TREE_INPUTS, learn_tree, network_outputs, neural_inputs
from .btc_swing_profit_policy import paper_high_cost, sigmoid
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day
from .btc_swing_training_history import training_rows

WAIT_HOURS = 24
WAIT = WAIT_HOURS * HOUR


def dip(row):
    return row["price"][0] < 0 < row["price"][1]


def wait_target(by_hour, at):
    """Follow the first eligible dip within 24h, irrespective of its eventual payoff."""
    for candidate in range(at + HOUR, at + WAIT + HOUR, HOUR):
        future = by_hour.get(candidate)
        if future is None:
            return None
        if dip(future):
            return future["net_usd"], candidate + LAG + HOLD
    return 0.0, at + WAIT


def target_rows(rows):
    by_hour = {row["at"]: row for row in rows}
    output = {}
    horizon = LAG + HOLD
    for at, row in by_hour.items():
        wait = wait_target(by_hour, at)
        if wait is not None:
            value, known = wait
            output[at] = (row["net_usd"], value, max(at + horizon, known))
    return output


def fit_models(rows, targets, cutoff, *, feature_names=FEATURES, tree_inputs=TREE_INPUTS):
    usable = [row for row in rows if row["at"] in targets and targets[row["at"]][2] < cutoff]
    if not usable:
        raise ValueError("No completed matched payoff targets before the fit cutoff")
    boundary = usable[len(usable) * 55 // 100]["at"]
    earlier = [row for row in usable if targets[row["at"]][2] < boundary]
    later = [row for row in usable if row["at"] >= boundary]
    if len(earlier) < 144 or not later:
        raise ValueError("Insufficient completed data for both training stages")
    price = [row["price"] for row in later]
    payouts = [targets[row["at"]][:2] for row in later]
    input_scale = StandardScaler().fit(price)
    target_scale = StandardScaler().fit(payouts)
    artifact = {
        "format_version": 1, "features": feature_names, "targets": ["buy_now_usd", "wait_usd"],
        "wait_hours": WAIT_HOURS, "center": input_scale.mean_.tolist(), "scale": input_scale.scale_.tolist(),
        "target_centers": target_scale.mean_.tolist(), "target_scales": target_scale.scale_.tolist(),
        "trees": [learn_tree([(row["at"], row["price"], row["net"]) for row in earlier], columns)
                  for columns in tree_inputs],
        "fit": {"tree_examples": len(earlier), "neural_examples": len(later),
                "last_tree_target_utc": iso(max(targets[row["at"]][2] for row in earlier)),
                "first_neural_decision_utc": iso(boundary),
                "last_neural_target_utc": iso(max(targets[row["at"]][2] for row in later)),
                "forecast_start_utc": iso(cutoff)},
    }
    mlp = MLPRegressor(hidden_layer_sizes=(16, 8), activation="tanh", alpha=0.10, max_iter=600,
                       random_state=42)
    mlp.fit([neural_inputs(artifact, values) for values in price], target_scale.transform(payouts))
    artifact["layers"] = [{"weights": w.T.tolist(), "bias": b.tolist()}
                          for w, b in zip(mlp.coefs_, mlp.intercepts_, strict=True)]
    artifact["iterations"] = int(mlp.n_iter_)
    return artifact


def predict(model, values):
    return tuple(c + s * x for c, s, x in zip(model["target_centers"], model["target_scales"],
                                             network_outputs(model, values), strict=True))


def risk_prediction(risk, features):
    value = risk["bias"] + sum(w * (x - c) / s for w, x, c, s in
                               zip(risk["weights"], features, risk["center"], risk["scale"], strict=True))
    return sigmoid(value)


def accept(row, use_wait):
    floor = max(0.0, row["wait_forecast_usd"]) if use_wait else 0.0
    return row["buy_forecast_usd"] > floor and row["risk"] < SIT_OUT


def replay(candles, reference, history):
    rows = list(training_rows(candles))
    by_hour = {row["at"]: row for row in rows}
    targets = target_rows(rows)
    output = {}
    for start, fold in reference.items():
        end = fold["end_exclusive"]
        a, b = map(utc_day, (start, end))
        artifact = fit_models(rows, targets, a)
        risk = history[start]["models"]["expanded"]["risk"]
        candidates = []
        for item in fold["forecasts"]:
            at = item["at"]
            row = by_hour[at]
            forecast_buy, forecast_wait = predict(artifact, row["price"])
            target = targets.get(at)
            known_in_fold = target is not None and target[2] < b
            score = risk_prediction(risk, row["price"])
            candidates.append((at, {"at": at, "buy_forecast_usd": forecast_buy, "wait_forecast_usd": forecast_wait,
                                    "risk": score, "dip": dip(row), "actual_buy_usd": row["net_usd"],
                                    "wait_actual_usd": target[1] if known_in_fold else None,
                                    "wait_target_available_utc": iso(target[2]) if known_in_fold else None}))
        selectors = {
            "buy_only": lambda row: accept(row, False),
            "two_judgments": lambda row: accept(row, True),
            "dip_rule": lambda row: row["dip"],
            "cash": lambda _: False,
        }
        policies = {
            name: {"base": evaluate(candles, candidates, selects, a, b),
                   "double_cost": paper_high_cost(candles, candidates, selects, a, b)}
            for name, selects in selectors.items()
        }
        if policies["dip_rule"] != history[start]["policies"]["dip_rule"]:
            raise ValueError("Matched dip benchmark differs from the earlier replay")
        forecasts = [r for _, r in candidates]
        by_at = {r["at"]: r for r in forecasts}
        original = policies["buy_only"]["base"]["trades"]
        blocked = [t for t in original if not accept(by_at[utc_day(t["decision_utc"])], True)]
        output[start] = {
            "end_exclusive": end, "model": artifact, "risk": risk, "policies": policies, "forecasts": forecasts,
            "diagnostics": {
                "blocked_buy_only_winners": sum(float(t["pnl_usd"]) > 0 for t in blocked),
                "blocked_buy_only_losers": sum(float(t["pnl_usd"]) < 0 for t in blocked),
                "buy_mae_usd": mean(abs(r["buy_forecast_usd"] - r["actual_buy_usd"]) for r in forecasts),
                "wait_mae_usd": mean(abs(r["wait_forecast_usd"] - r["wait_actual_usd"])
                                     for r in forecasts if r["wait_actual_usd"] is not None),
            },
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    for name in ("reference", "history", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        batch = read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    reference = json.loads(args.reference.read_text(encoding="utf-8"))["hybrid"]
    history = json.loads(args.history.read_text(encoding="utf-8"))["replays"]
    report = replay(candles, reference, history)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
