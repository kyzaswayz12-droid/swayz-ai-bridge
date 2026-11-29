"""Measure the contribution of candle shapes, named patterns and book changes."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import mean

from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from .btc_style_research import read_candles
from .btc_swing_context_experiment import independent
from .btc_swing_hybrid import FEATURES
from .btc_swing_market_structure import BOOK, PATTERNS, SHAPE, candle_features, read_bars, read_book_changes
from .btc_swing_profit_policy import paper_high_cost
from .btc_swing_single_position import evaluate, utc_day
from .btc_swing_training_history import training_rows
from .btc_swing_two_judgments import accept, fit_models, predict, target_rows


def book_pilot(rows, features, targets, changes, reference):
    matched = [row for row in rows if row["at"] in changes and row["at"] in targets]
    output = {}
    for start, prior in reference.items():
        a, b = map(utc_day, (start, prior["end_exclusive"]))
        fit = [row for row in matched if targets[row["at"]][2] < a]
        candidates = {row["at"] for row in prior["forecasts"]}
        test = independent([row for row in matched if row["at"] in candidates and targets[row["at"]][2] < b])
        count = len(independent(fit))
        report = {"fitting_hours": len(fit), "fitting_nonoverlapping": count, "test_nonoverlapping": len(test)}
        if count < 5 or not test:
            output[start] = {**report, "status": "insufficient_matched_history"}
            continue
        for name, use_book in (("candles", False), ("candles_and_book", True)):
            def vector(row):
                at = row["at"]
                shape, chart = features[at]
                return (*row["price"], *shape, *chart, *(changes[at] if use_book else ()))

            x = [vector(row) for row in fit]
            scale = StandardScaler().fit(x)
            model = Ridge(alpha=25).fit(scale.transform(x), [targets[row["at"]][:2] for row in fit])
            predictions = model.predict(scale.transform([vector(row) for row in test]))
            report[name] = {"buy_mae_usd": mean(abs(float(pred[0]) - targets[row["at"]][0])
                                                for pred, row in zip(predictions, test, strict=True)),
                            "wait_mae_usd": mean(abs(float(pred[1]) - targets[row["at"]][1])
                                                 for pred, row in zip(predictions, test, strict=True)),
                            "center": scale.mean_.tolist(), "scale": scale.scale_.tolist(),
                            "weights": model.coef_.tolist(), "bias": model.intercept_.tolist()}
        output[start] = {**report, "status": "exploratory"}
    return {"matched_hours": len(matched), "windows": output}


def replay(candles, bars, changes, reference):
    rows = list(training_rows(candles))
    features = {row["at"]: candle_features(bars, row["at"]) for row in rows}
    if any(value is None for value in features.values()):
        raise ValueError("Candle structure must cover the same hours as the price-only experiment")
    targets = target_rows(rows)
    output = {}
    selections = {"candle_shape": (*FEATURES, *SHAPE), "shape_and_patterns": (*FEATURES, *SHAPE, *PATTERNS)}
    for variant, names in selections.items():
        indexes = len(names) - len(FEATURES)

        def augment(row):
            geom, chart = features[row["at"]]
            return (*row["price"], *(geom + chart)[:indexes])

        augmented = [{**row, "price": augment(row)} for row in rows]
        by_at = {row["at"]: row for row in augmented}
        output[variant] = {}
        for start, prior in reference.items():
            a, b = map(utc_day, (start, prior["end_exclusive"]))
            model = fit_models(augmented, targets, a, feature_names=names)
            candidates = []
            for row in prior["forecasts"]:
                at = row["at"]
                buy, wait = predict(model, by_at[at]["price"])
                candidates.append((at, {"at": at, "buy_forecast_usd": buy, "wait_forecast_usd": wait,
                                        "risk": row["risk"],
                                        "pattern_flags": [key for key, value in zip(PATTERNS, features[at][1], strict=True)
                                                          if value]}))
            def selects(row):
                return accept(row, True)

            result = {"base": evaluate(candles, candidates, selects, a, b),
                      "double_cost": paper_high_cost(candles, candidates, selects, a, b)}
            output[variant][start] = {"end_exclusive": prior["end_exclusive"], "model": model, "policy": result,
                                      "forecasts": [row for _, row in candidates]}
    events = Counter(pattern for fold in output["shape_and_patterns"].values()
                     for row in fold["forecasts"] for pattern in row["pattern_flags"])
    return {"candle_models": output, "pattern_counts": {key: events[key] for key in PATTERNS},
            "baselines": {start: {key: value for key, value in prior["policies"].items()}
                          for start, prior in reference.items()},
            "book_feature_names": BOOK, "book_pilot": book_pilot(rows, features, targets, changes, reference)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--quotes", type=Path, action="append", default=[])
    parser.add_argument("--book-cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for file in args.candles:
        data = read_candles(file)
        if candles.keys() & data.keys():
            parser.error("Candle files overlap")
        candles.update(data)
    if args.book_cache.exists():
        changes = {int(at): row for at, row in json.loads(args.book_cache.read_text()).items()}
    else:
        if not args.quotes:
            parser.error("Quote files are required to build the book cache")
        changes = read_book_changes(args.quotes)
        with args.book_cache.open("x", encoding="utf-8") as stream:
            json.dump(changes, stream, allow_nan=False)
    prior = json.loads(args.reference.read_text())
    report = replay(candles, read_bars(args.candles), changes, prior)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
