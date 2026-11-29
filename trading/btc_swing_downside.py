"""Train a tree-assisted neural network to forecast swing return and downside."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from .btc_style_research import CANDLE_SLIPPAGE, HOUR, POLICY, read_candles, swing_cases
from .btc_swing_hybrid import (
    FEATURES, TREE_INPUTS, example_features, fitting_stages, learn_tree, network_outputs, neural_inputs,
)
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day

RISK_LIMIT_BPS = 500


def marked_downside(candles, decision):
    opened = decision + LAG
    entry_price = candles[opened][0] * (1 + CANDLE_SLIPPAGE) * (1 + POLICY.fee_rate)
    low_open = min(candles[at][0] for at in range(opened, opened + HOLD + HOUR, HOUR))
    worst_proceeds = low_open * (1 - CANDLE_SLIPPAGE) * (1 - POLICY.fee_rate)
    return max(0.0, float((entry_price - worst_proceeds) / entry_price * 10_000))


def fit_model(rows, downside, before):
    from sklearn.neural_network import MLPRegressor
    from sklearn.preprocessing import StandardScaler

    tree_rows, neural_rows = fitting_stages(rows, before)
    features = [values for _, values, _ in neural_rows]
    targets = [[value, downside[at]] for at, _, value in neural_rows]
    features_scale = StandardScaler().fit(features)
    target_scale = StandardScaler().fit(targets)
    artifact = {
        "format_version": 1, "features": FEATURES,
        "targets": ["net_return_bps", "marked_downside_bps"],
        "center": features_scale.mean_.tolist(), "scale": features_scale.scale_.tolist(),
        "target_centers": target_scale.mean_.tolist(), "target_scales": target_scale.scale_.tolist(),
        "trees": [learn_tree(tree_rows, columns) for columns in TREE_INPUTS],
        "fit": {"tree_rows": len(tree_rows), "neural_rows": len(neural_rows),
                "tree_last_outcome": iso(tree_rows[-1][0] + LAG + HOLD),
                "neural_first_example": iso(neural_rows[0][0]),
                "neural_last_outcome": iso(neural_rows[-1][0] + LAG + HOLD),
                "forecast_start": iso(before)},
        "risk_limit_bps": RISK_LIMIT_BPS,
    }
    network = MLPRegressor(hidden_layer_sizes=(16, 8), activation="tanh", solver="adam",
                           alpha=0.01, max_iter=1200, random_state=42)
    network.fit([neural_inputs(artifact, row) for row in features], target_scale.transform(targets))
    artifact["layers"] = [{"weights": weight.T.tolist(), "bias": bias.tolist()}
                          for weight, bias in zip(network.coefs_, network.intercepts_, strict=True)]
    artifact["iterations"] = network.n_iter_
    return artifact


def predict(artifact, values):
    expected, downside = (
        center + scale * output for center, scale, output in zip(
            artifact["target_centers"], artifact["target_scales"], network_outputs(artifact, values), strict=True,
        )
    )
    return expected, max(0.0, downside)


def accepts(row):
    return row["expected_bps"] > 0 and row["risk_bps"] <= RISK_LIMIT_BPS


def risk_calibration(rows):
    output = {}
    for label, flagged in (("within_limit", False), ("above_limit", True)):
        samples = [row for row in rows if row["actual_downside_bps"] is not None
                   and (row["risk_bps"] > RISK_LIMIT_BPS) == flagged]
        if samples:
            output[label] = {
                "examples": len(samples),
                "predicted_mean_bps": mean(row["risk_bps"] for row in samples),
                "observed_mean_bps": mean(row["actual_downside_bps"] for row in samples),
                "observed_above_limit": sum(row["actual_downside_bps"] > RISK_LIMIT_BPS for row in samples),
                "downside_mae_bps": mean(abs(row["risk_bps"] - row["actual_downside_bps"]) for row in samples),
            }
    return output


def replay(candles, periods):
    originals = {row["at_utc"]: row for row in swing_cases(candles)
                 if row["style"] == "swing_72h" and row["side"] == "long"}
    by_decision = {}
    downside = {}
    for decision, row in originals.items():
        at = int(datetime.fromisoformat(decision).timestamp())
        values = example_features(candles, at, row["features"])
        if values is not None:
            by_decision[decision] = (at, values, row["net_bps"])
            if row["net_bps"] is not None:
                downside[at] = marked_downside(candles, at)
    order = list(by_decision.values())
    output = {}
    for start, prior in periods.items():
        end = prior["end_exclusive"]
        start_at, end_at = map(utc_day, (start, end))
        artifact = fit_model(order, downside, start_at)
        candidates = []
        for previous in prior["forecasts"]:
            decision = previous["decision_utc"]
            at, values, actual = by_decision[decision]
            expected, risk = predict(artifact, values)
            candidates.append((at, {
                "decision_utc": decision, "expected_bps": expected, "risk_bps": risk,
                "actual_return_bps": actual, "actual_downside_bps": downside.get(at),
                "old_expected_bps": previous["hybrid"],
            }))
        selectors = {
            "original": lambda row: row["old_expected_bps"] > 0,
            "dual_output_return_only": lambda row: row["expected_bps"] > 0,
            "dual_output_with_limit": accepts,
        }
        policies = {
            name: {
                "base": evaluate(candles, candidates, select, start_at, end_at),
                "double_cost": evaluate(candles, candidates, select, start_at, end_at,
                                        fee_rate=2 * POLICY.fee_rate, slippage=2 * CANDLE_SLIPPAGE),
            }
            for name, select in selectors.items()
        }
        if policies["original"] != prior["policies"]["hybrid"]:
            raise ValueError("Original policy differs from the earlier replay")
        rows = [row for _, row in candidates]
        all_by_date = {row["decision_utc"]: row for row in rows}
        without_limit = policies["dual_output_return_only"]["base"]["trades"]
        blocked = [trade for trade in without_limit if not accepts(all_by_date[trade["decision_utc"]])
                   and trade["pnl_usd"] is not None]
        output[start] = {
            "end_exclusive": end, "model": artifact, "policies": policies,
            "calibration_all_labeled": risk_calibration(rows),
            "calibration_positive_forecasts": risk_calibration([row for row in rows if row["expected_bps"] > 0]),
            "blocked_from_return_only": {"count": len(blocked),
                                         "winners": sum(float(trade["pnl_usd"]) > 0 for trade in blocked),
                                         "losers": sum(float(trade["pnl_usd"]) < 0 for trade in blocked)},
            "forecasts": rows,
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--historical-candles", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candles, historical = read_candles(args.candles), read_candles(args.historical_candles)
    if historical.keys() & candles.keys():
        parser.error("Historical and development candles overlap")
    prior = json.loads(args.reference.read_text(encoding="utf-8"))
    output = {"historical": replay(historical | candles, prior["historical"]),
              "development": replay(candles, prior["development"])}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(output, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
