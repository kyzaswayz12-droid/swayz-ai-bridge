"""Compare short and expanded price-only training histories on the same replay."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .btc_style_research import read_candles
from .btc_swing_context_data import macro_timeline
from .btc_swing_context_experiment import SIT_OUT, independent, metrics, observations
from .btc_swing_decision_journal import standalone_result
from .btc_swing_hybrid import FEATURES, TREE_INPUTS, fitting_stages, learn_tree, neural_inputs
from .btc_swing_profit_policy import decision_advantages, fit_classifier, paper_high_cost, probabilities, sigmoid
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day

PREVIOUS_START = "2024-12-01"
NO_CONTEXT = macro_timeline([])


def training_rows(candles):
    for row in observations(candles, {}, NO_CONTEXT, {"funding": {}, "premium": {}}, {}):
        outcome = standalone_result(candles, row["at"])
        yield {**row, "net_usd": float(outcome["take_usd"])}


def fit_policy(rows, cutoff):
    by_at = {row["at"]: row for row in rows}
    tree, neural = fitting_stages([(row["at"], row["price"], row["net"]) for row in rows], cutoff)
    neural = [by_at[at] for at, _, _ in neural]
    scale = StandardScaler().fit([row["price"] for row in neural])
    artifact = {
        "format_version": 1, "features": FEATURES, "center": scale.mean_.tolist(), "scale": scale.scale_.tolist(),
        "trees": [learn_tree(tree, columns) for columns in TREE_INPUTS],
    }
    advantages = decision_advantages(neural)
    weight = mean(map(abs, advantages)) or 1
    action = fit_classifier(artifact, [neural_inputs(artifact, row["price"]) for row in neural],
                            [int(a > 0) for a in advantages], [abs(a) / weight for a in advantages])
    risk_rows = [row for row in rows if row["at"] + HOLD + LAG < cutoff]
    risk_values = [row["price"] for row in risk_rows]
    risk_scale = StandardScaler().fit(risk_values)
    risk_model = LogisticRegression(C=0.1, max_iter=300).fit(
        risk_scale.transform(risk_values), [row["event"] for row in risk_rows],
    )
    return {
        "action": action,
        "risk": {"center": risk_scale.mean_.tolist(), "scale": risk_scale.scale_.tolist(),
                 "weights": risk_model.coef_[0].tolist(), "bias": float(risk_model.intercept_[0])},
        "fit": {"tree_examples": len(tree), "neural_examples": len(neural),
                "risk_examples": len(risk_rows), "nonoverlapping_risk_examples": len(independent(risk_rows)),
                "first_decision": iso(risk_rows[0]["at"]), "tree_last_outcome": iso(tree[-1][0] + LAG + HOLD),
                "neural_first_decision": iso(neural[0]["at"]),
                "neural_last_outcome": iso(neural[-1]["at"] + LAG + HOLD), "forecast_start": iso(cutoff)},
    }


def predict(model, price):
    risk = model["risk"]
    raw = risk["bias"] + sum(w * (x - c) / s for x, c, s, w in
                             zip(price, risk["center"], risk["scale"], risk["weights"], strict=True))
    return probabilities(model["action"], price).get(1, 0), sigmoid(raw)


def replay(short, extra, reference):
    if short.keys() & extra.keys() or any(at >= utc_day(PREVIOUS_START) for at in extra):
        raise ValueError("Expanded candle history must precede the original candles")
    if any(at < utc_day(PREVIOUS_START) for at in short):
        raise ValueError("Short-history candles begin before the existing history cutoff")
    candles = extra | short
    expanded = list(training_rows(candles))
    previous = list(training_rows(short))
    by_at = {row["at"]: row for row in previous}
    output = {}
    for start, prior in reference.items():
        end = prior["end_exclusive"]
        a, b = map(utc_day, (start, end))
        models = {name: fit_policy(data, a) for name, data in (("short", previous), ("expanded", expanded))}
        candidates = []
        for forecast in prior["forecasts"]:
            at = forecast["at"]
            row = by_at[at]
            candidates.append((at, {
                "at": at, "decision_utc": iso(at), "event": row["event"], "dip": row["price"][0] < 0 < row["price"][1],
                **{name: dict(zip(("buy_score", "risk"), predict(model, row["price"]), strict=True))
                   for name, model in models.items()},
            }))
        selectors = {"short": lambda row: row["short"]["buy_score"] > 0.5 and row["short"]["risk"] < SIT_OUT,
                     "expanded": lambda row: row["expanded"]["buy_score"] > 0.5 and row["expanded"]["risk"] < SIT_OUT,
                     "dip_rule": lambda row: row["dip"], "cash": lambda _: False}
        policies = {
            name: {"base": evaluate(candles, candidates, select, a, b),
                   "double_cost": paper_high_cost(candles, candidates, select, a, b)}
            for name, select in selectors.items()
        }
        episodes = independent([row for _, row in candidates])
        output[start] = {"end_exclusive": end, "models": models, "policies": policies,
                         "risk_nonoverlapping": {key: metrics(episodes, [r[key]["risk"] for r in episodes])
                                                 for key in models},
                         "forecasts": [row for _, row in candidates]}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    parser.add_argument("--extra", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    short = {}
    for path in args.candles:
        candles = read_candles(path)
        if short.keys() & candles.keys():
            parser.error("Short-history candle files overlap")
        short.update(candles)
    reference = json.loads(args.reference.read_text(encoding="utf-8"))["hybrid"]
    extra = read_candles(args.extra)
    report = {"data": {"original_candles": len(short), "added_candles": len(extra),
                       "added_start_utc": iso(min(extra)), "added_last_bucket_utc": iso(max(extra))},
              "replays": replay(short, extra, reference)}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
