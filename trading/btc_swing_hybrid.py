"""Train and replay a BTC/USD swing network that learns from tree leaves."""
import argparse
from datetime import datetime
import json
from math import tanh
from pathlib import Path
from statistics import mean
from struct import pack, unpack

from .btc_hourly_payoff import expected_payoff
from .btc_style_research import CANDLE_SLIPPAGE, HOUR, POLICY, read_candles, swing_cases
from .btc_swing_single_position import HOLD, LAG, MONTHS, evaluate, fit_before, iso, utc_day
from .btc_swing_trend_feedback import HISTORICAL_MONTHS, broader_trend
from .pretraining import FINAL_TEST_FROM

FEATURES = ("return_24h_bps", "return_7d_bps", "return_30d_bps", "volatility_24h_bps",
            "log_volume_last_hour", "weekend_utc")
TREE_INPUTS = ((0, 1, 2), (0, 3, 4, 5))


def example_features(candles, at, original):
    latest = at - HOUR
    month_ago = latest - 30 * 24 * HOUR
    week_return = broader_trend(candles, at)
    if week_return is None or month_ago not in candles:
        return None
    month_return = float((candles[latest][1] / candles[month_ago][1] - 1) * 10_000)
    return original[0], week_return, month_return, original[1], original[3], original[4]


def identify_leaf(tree, values):
    index = 0
    node = tree["nodes"][index]
    while node["left"] != -1:
        feature = unpack("f", pack("f", values[node["feature"]]))[0]
        index = node["left"] if feature <= node["threshold"] else node["right"]
        node = tree["nodes"][index]
    return index


def neural_inputs(artifact, values):
    inputs = [(x - center) / scale for x, center, scale
              in zip(values, artifact["center"], artifact["scale"], strict=True)]
    for tree in artifact["trees"]:
        leaf = identify_leaf(tree, values)
        inputs.extend(float(leaf == candidate) for candidate in tree["leaves"])
    return inputs


def network_outputs(artifact, values):
    inputs = neural_inputs(artifact, values)
    for index, layer in enumerate(artifact["layers"]):
        inputs = [bias + sum(weight * value for weight, value in zip(weights, inputs, strict=True))
                  for weights, bias in zip(layer["weights"], layer["bias"], strict=True)]
        if index < len(artifact["layers"]) - 1:
            inputs = [tanh(value) for value in inputs]
    return inputs


def forecast(artifact, values):
    return artifact["target_center"] + artifact["target_scale"] * network_outputs(artifact, values)[0]


def learn_tree(rows, columns):
    from sklearn.tree import DecisionTreeRegressor

    tree = DecisionTreeRegressor(max_depth=2, min_samples_leaf=72, random_state=42)
    tree.fit([[values[i] for i in columns] for _, values, _ in rows],
             [target for _, _, target in rows])
    fit = tree.tree_
    nodes = []
    for left, right, local_feature, threshold, samples, value in zip(
        fit.children_left, fit.children_right, fit.feature, fit.threshold,
        fit.n_node_samples, fit.value, strict=True,
    ):
        nodes.append({
            "left": int(left), "right": int(right),
            "feature": columns[local_feature] if left != -1 else None,
            "threshold": float(threshold) if left != -1 else None,
            "fitting_examples": int(samples), "mean_net_return_bps": float(value.item()),
        })
    return {"encode": "one_hot", "nodes": nodes,
            "leaves": [i for i, node in enumerate(nodes) if node["left"] == -1]}


def fitting_stages(rows, before):
    usable = [row for row in rows if row[0] + LAG + HOLD < before and row[2] is not None]
    if not usable:
        raise ValueError("No completed training outcomes before the forecast period")
    boundary = usable[len(usable) * 55 // 100][0]
    tree_rows = [row for row in usable if row[0] + LAG + HOLD < boundary]
    neural_rows = [row for row in usable if row[0] >= boundary]
    if len(tree_rows) < 144 or not neural_rows:
        raise ValueError("Not enough labeled examples for separated tree and neural fits")
    return tree_rows, neural_rows


def fit_pair(rows, before):
    from sklearn.neural_network import MLPRegressor
    from sklearn.preprocessing import StandardScaler

    tree_rows, neural_rows = fitting_stages(rows, before)
    standardizer = StandardScaler().fit([values for _, values, _ in neural_rows])
    targets = [[target] for _, _, target in neural_rows]
    target_scale = StandardScaler().fit(targets)
    artifact = {
        "format_version": 1,
        "features": FEATURES, "center": standardizer.mean_.tolist(), "scale": standardizer.scale_.tolist(),
        "target_center": float(target_scale.mean_[0]), "target_scale": float(target_scale.scale_[0]),
        "fit": {"tree_rows": len(tree_rows), "neural_rows": len(neural_rows),
                "tree_last_outcome": iso(tree_rows[-1][0] + LAG + HOLD),
                "neural_first_example": iso(neural_rows[0][0]),
                "neural_last_outcome": iso(neural_rows[-1][0] + LAG + HOLD), "forecast_start": iso(before)},
    }
    training_target = target_scale.transform(targets).ravel()
    models = {}
    trees = [learn_tree(tree_rows, columns) for columns in TREE_INPUTS]
    for name, features in (("hybrid", trees), ("neural_only", [])):
        network = {**artifact, "trees": features}
        mlp = MLPRegressor(hidden_layer_sizes=(16, 8), activation="tanh", solver="adam",
                           alpha=0.01, max_iter=1200, random_state=42)
        mlp.fit([neural_inputs(network, x) for _, x, _ in neural_rows], training_target)
        network["layers"] = [{"weights": weight.T.tolist(), "bias": bias.tolist()}
                             for weight, bias in zip(mlp.coefs_, mlp.intercepts_, strict=True)]
        network["iterations"] = mlp.n_iter_
        models[name] = network
    return models


def error_metrics(rows, name):
    resolved = [row for row in rows if row["actual_bps"] is not None]
    return {"examples": len(resolved),
            "mae_bps": mean(abs(row[name] - row["actual_bps"]) for row in resolved),
            "buy_signals_on_nonprofitable_examples": sum(row[name] > 0 >= row["actual_bps"] for row in resolved),
            "missed_profitable_examples": sum(row[name] <= 0 < row["actual_bps"] for row in resolved)}


def replay(candles, boundaries, frozen):
    original = [(int(datetime.fromisoformat(row["at_utc"]).timestamp()), row) for row in swing_cases(candles)
                if row["style"] == "swing_72h" and row["side"] == "long"]
    features = {at: x for at, row in original if (x := example_features(candles, at, row["features"])) is not None}
    examples = [(at, features[at], row["net_bps"]) for at, row in original if at in features]
    result = {}
    for start, end in zip(boundaries, boundaries[1:]):
        start_at, end_at = map(utc_day, (start, end))
        models = fit_pair(examples, start_at)
        linear = frozen if start == MONTHS[-1] else fit_before(original, start_at)
        evaluated = []
        for at, row in original:
            if at not in features or not start_at <= at or at + LAG + HOLD >= end_at:
                continue
            x = features[at]
            evaluated.append((at, {
                "decision_utc": iso(at), "actual_bps": row["net_bps"],
                "linear": expected_payoff(linear, linear, row["features"]),
                "neural_only": forecast(models["neural_only"], x),
                "hybrid": forecast(models["hybrid"], x),
                "dip_rule": x[0] < 0 and x[1] > 0,
            }))
        selectors = {name: (lambda row, key=name: row[key] > 0)
                     for name in ("linear", "neural_only", "hybrid", "dip_rule")}
        snapshots = {}
        for name, selects in selectors.items():
            snapshots[name] = {
                "base": evaluate(candles, evaluated, selects, start_at, end_at),
                "double_cost": evaluate(candles, evaluated, selects, start_at, end_at,
                                        fee_rate=2 * POLICY.fee_rate, slippage=2 * CANDLE_SLIPPAGE),
            }
        rows = [row for _, row in evaluated]
        result[start] = {"end_exclusive": end, "fits": models, "policies": snapshots, "forecasts": rows,
                         "errors": {name: error_metrics(rows, name) for name in ("linear", "neural_only", "hybrid")}}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--historical-candles", type=Path, required=True)
    parser.add_argument("--frozen-comparison", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candles = read_candles(args.candles)
    historical = read_candles(args.historical_candles)
    if historical.keys() & candles.keys():
        parser.error("Historical and development candles overlap")
    frozen = json.loads(args.frozen_comparison.read_text())["swing_72h/long"]["predictor"]
    # Keep the historical and later rule replays comparable with their prior dataset windows.
    result = {"historical": replay(historical | candles, HISTORICAL_MONTHS, frozen),
              "development": replay(candles, (*MONTHS, FINAL_TEST_FROM.isoformat()), frozen)}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
