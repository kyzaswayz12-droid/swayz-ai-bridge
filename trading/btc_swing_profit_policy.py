"""Learn BTC/USD swing payoffs and capacity-aware paper decisions."""
import argparse
from bisect import bisect_left
from datetime import datetime
import json
from math import exp
from pathlib import Path
from statistics import mean

from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from .btc_style_research import CANDLE_SLIPPAGE, POLICY, read_candles
from .btc_swing_context_data import macro_timeline
from .btc_swing_context_experiment import NAMES, SIT_OUT, independent, metrics, observations, values
from .btc_swing_decision_journal import GROUPS, selected, standalone_result
from .btc_swing_hybrid import FEATURES, TREE_INPUTS, fitting_stages, learn_tree, network_outputs, neural_inputs
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day

BUCKETS = ("loss_over_3pct", "loss_up_to_3pct_or_flat", "gain_up_to_3pct", "gain_over_3pct")


def bucket(net_bps):
    if net_bps <= -300:
        return 0
    if net_bps <= 0:
        return 1
    if net_bps <= 300:
        return 2
    return 3


def decision_advantages(rows):
    """Hindsight labels for training only, conditional on being flat at this hour."""
    times = [row["at"] for row in rows]
    future = [0.0] * (len(times) + 1)
    advantage = [0.0] * len(times)
    for i in range(len(times) - 1, -1, -1):
        after_exit = bisect_left(times, times[i] + LAG + HOLD, lo=i + 1)
        take = rows[i]["net_usd"] + future[after_exit]
        wait = future[i + 1]
        advantage[i] = take - wait
        future[i] = max(take, wait)
    return advantage


def fit_classifier(artifact, inputs, target, weights=None):
    model = MLPClassifier(hidden_layer_sizes=(16, 8), activation="tanh", alpha=0.10,
                          max_iter=600, random_state=42)
    model.fit(inputs, target, sample_weight=weights)
    return {**artifact, "classes": model.classes_.tolist(), "iterations": int(model.n_iter_),
            "layers": [{"weights": w.T.tolist(), "bias": b.tolist()}
                       for w, b in zip(model.coefs_, model.intercepts_, strict=True)]}


def fit_models(rows, start):
    by_at = {row["at"]: row for row in rows}
    earlier, later = fitting_stages([(r["at"], r["price"], r["net"]) for r in rows], start)
    later = [by_at[at] for at, _, _ in later]
    ctx = [values(row, GROUPS) for row in later]
    scaler = StandardScaler().fit(ctx)
    common = {
        "format_version": 1, "features": [*FEATURES, *(name for group in GROUPS for name in NAMES[group])],
        "center": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
        "trees": [learn_tree(earlier, columns) for columns in TREE_INPUTS],
    }
    inputs = [neural_inputs(common, row) for row in ctx]
    targets = [bucket(row["net"]) for row in later]
    payoff = fit_classifier(common, inputs, targets)
    payoff["mean_bps_by_class"] = {
        str(code): mean(r["net"] for r, label in zip(later, targets, strict=True) if label == code)
        for code in payoff["classes"]
    }
    advantage = decision_advantages(later)
    scale = mean(map(abs, advantage)) or 1
    action = fit_classifier(common, inputs, [int(v > 0) for v in advantage],
                            [abs(v) / scale for v in advantage])
    risk_rows = [r for r in rows if r["at"] + LAG + HOLD < start]
    raw_risk = [r["price"] for r in risk_rows]
    risk_scaler = StandardScaler().fit(raw_risk)
    risk = LogisticRegression(C=0.1, max_iter=300).fit(risk_scaler.transform(raw_risk),
                                                       [r["event"] for r in risk_rows])
    return {
        "payoff": payoff, "action": action,
        "risk": {"center": risk_scaler.mean_.tolist(), "scale": risk_scaler.scale_.tolist(),
                 "weights": risk.coef_[0].tolist(), "bias": float(risk.intercept_[0]), "features": FEATURES},
        "fit": {"forecast_start_utc": iso(start), "tree_last_outcome_utc": iso(earlier[-1][0] + LAG + HOLD),
                "neural_first_decision_utc": iso(later[0]["at"]),
                "last_neural_outcome_utc": iso(later[-1]["at"] + LAG + HOLD),
                "neural_examples": len(later), "journal_examples": sum(r["from_journal"] for r in later),
                "risk_limit": SIT_OUT},
    }


def sigmoid(score):
    return 1 / (1 + exp(-max(-40, min(40, score))))


def probabilities(artifact, inputs):
    raw = network_outputs(artifact, inputs)
    classes = artifact["classes"]
    if len(classes) == 2:
        p = sigmoid(raw[0])
        return dict(zip(classes, (1 - p, p), strict=True))
    offset = max(raw)
    weights = [exp(x - offset) for x in raw]
    total = sum(weights)
    return dict(zip(classes, (x / total for x in weights), strict=True))


def payoff_breakdown(model, inputs):
    probs = probabilities(model, inputs)
    p_win = sum(p for label, p in probs.items() if label >= 2)
    p_loss_or_flat = sum(p for label, p in probs.items() if label < 2)
    upside = sum(probs[code] * model["mean_bps_by_class"][str(code)] for code in probs if code >= 2)
    downside = -sum(probs[code] * model["mean_bps_by_class"][str(code)] for code in probs if code < 2)
    return {"win_probability": p_win, "gain_if_win_bps": upside / p_win if p_win else None,
            "loss_if_not_win_bps": downside / p_loss_or_flat if p_loss_or_flat else None,
            "expected_net_bps": upside - downside,
            "bucket_probabilities": {BUCKETS[code]: p for code, p in probs.items()}}


def predict(model, row):
    ctx = values(row, GROUPS)
    risk = model["risk"]
    raw_risk = risk["bias"] + sum(w * (x - c) / s for x, c, s, w in
                                  zip(row["price"], risk["center"], risk["scale"], risk["weights"], strict=True))
    return {**payoff_breakdown(model["payoff"], ctx), "action_score": probabilities(model["action"], ctx).get(1, 0),
            "large_loss_probability": sigmoid(raw_risk)}


def paper_high_cost(candles, rows, select, start, end):
    return evaluate(candles, rows, select, start, end, fee_rate=2 * POLICY.fee_rate,
                    slippage=2 * CANDLE_SLIPPAGE)


def replay(candles, contexts, reference, notes):
    students = {}
    for source in contexts:
        if any(source[g] is None for g in GROUPS):
            continue
        at = source["at"]
        note = notes.get(at)
        review = note["review_after_close"] if note else standalone_result(candles, at)
        if datetime.fromisoformat(review["available_at_utc"]).timestamp() != at + LAG + HOLD:
            raise ValueError("Journal outcome time disagrees with fixed hold")
        if abs(review["net_return_bps"] - source["net"]) > 1e-7:
            raise ValueError("Journal payoff disagrees with price replay")
        students[at] = {**source, "net_usd": float(review["take_usd"]), "from_journal": note is not None}
    output = {}
    for start, period in reference.items():
        end = period["end_exclusive"]
        a, b = map(utc_day, (start, end))
        model = fit_models(list(students.values()), a)
        candidates = []
        scored = []
        for original in period["forecasts"]:
            at = original["at"]
            row = students[at]
            forecast = {**original, **predict(model, row), "actual_return_bps": row["net"],
                        "dip": row["price"][0] < 0 < row["price"][1]}
            candidates.append((at, forecast))
            scored.append(forecast)
        threshold = period["models"]["context"]["threshold"]
        selectors = {
            "current": lambda row: selected(row, threshold),
            "payoff": lambda row: row["expected_net_bps"] > 0 and row["large_loss_probability"] < SIT_OUT,
            "learned_decision": lambda row: row["action_score"] > 0.5 and row["large_loss_probability"] < SIT_OUT,
            "learned_without_risk_limit": lambda row: row["action_score"] > 0.5,
            "dip_rule": lambda row: row["dip"],
            "cash": lambda _: False,
        }
        policies = {
            key: {"base": evaluate(candles, candidates, select, a, b),
                  "double_cost": paper_high_cost(candles, candidates, select, a, b)}
            for key, select in selectors.items()
        }
        if policies["current"] != period["policies"]["context"]:
            raise ValueError("Current strategy differs from frozen reference")
        episodes = independent(scored)
        output[start] = {
            "end_exclusive": end, "model": model, "policies": policies, "forecasts": scored,
            "risk_nonoverlapping": {
                "learned_risk": metrics(episodes, [row["large_loss_probability"] for row in episodes]),
                "historical_frequency": metrics(episodes, [row["frequency"] for row in episodes]),
            },
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    for name in ("reference", "journal", "liquidity", "macro", "derivatives", "oi", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        batch = read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    reference = json.loads(args.reference.read_text())["hybrid"]
    liquidity = {int(k): v for k, v in json.loads(args.liquidity.read_text()).items()}
    macro = macro_timeline(json.loads(args.macro.read_text()))
    contexts = observations(candles, liquidity, macro, json.loads(args.derivatives.read_text()),
                            json.loads(args.oi.read_text()))
    with args.journal.open(encoding="utf-8") as stream:
        notes = {int(datetime.fromisoformat(note["decision_utc"]).timestamp()): note
                 for note in map(json.loads, stream)}
    result = replay(candles, contexts, reference, notes)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
