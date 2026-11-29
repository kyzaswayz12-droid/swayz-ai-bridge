"""Replay point-in-time cross-market features in the BTC swing model."""
import argparse
import json
from pathlib import Path
from statistics import mean

from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from .btc_style_research import read_candles
from .btc_swing_context_experiment import independent
from .btc_swing_cross_market_data import (
    FEATURES_BY_SOURCE, dollar_archive, features, nasdaq_rows, timeline, treasury_rows,
)
from .btc_swing_hybrid import FEATURES
from .btc_swing_market_structure import SHAPE, read_bars, shape
from .btc_swing_profit_policy import paper_high_cost
from .btc_swing_single_position import HOUR, evaluate, utc_day
from .btc_swing_training_history import training_rows
from .btc_swing_two_judgments import accept, dip, fit_models, predict, target_rows

BASE_FEATURES = (*FEATURES, *SHAPE)
WITH_MARKETS = (*BASE_FEATURES, *(feature for group in FEATURES_BY_SOURCE.values() for feature in group))


def normalize(nasdaq, treasury, archives):
    return {"nasdaq100": list(nasdaq_rows(nasdaq)), "treasury_2y": list(treasury_rows(treasury)),
            "broad_dollar": [dollar_archive(path) for path in sorted(archives)]}


def vector(row, group):
    base = row["base_features"]
    return base if group is None else (*base, *row["markets"][group])


def single_source(rows, test, targets, start):
    train = [r for r in rows if r["at"] in targets and targets[r["at"]][2] < start]
    output = {}
    for name in (None, *FEATURES_BY_SOURCE):
        train_x = [vector(r, name) for r in train]
        scale = StandardScaler().fit(train_x)
        predictor = Ridge(alpha=25).fit(scale.transform(train_x), [targets[r["at"]][:2] for r in train])
        forecasts = predictor.predict(scale.transform([vector(r, name) for r in test]))
        outcomes = [targets[r["at"]][:2] for r in test]
        output[name or "price_and_candle_shape"] = {
            "windows": len(test),
            "buy_mae_usd": mean(abs(float(p[0]) - y[0]) for p, y in zip(forecasts, outcomes, strict=True)),
            "wait_mae_usd": mean(abs(float(p[1]) - y[1]) for p, y in zip(forecasts, outcomes, strict=True)),
        }
    return output


def replay(candles, bars, markets, reference, baseline):
    source = timeline(markets)
    plain = list(training_rows(candles))
    targets = target_rows(plain)
    coupled = []
    for row in plain:
        at = row["at"]
        unscaled = features(source, at)
        if unscaled is None:
            raise ValueError("Cross-market data must match the baseline model's training dates")
        base = (*row["price"], *shape(bars[at-HOUR]))
        model_input = (*base, *(v for group in FEATURES_BY_SOURCE for v in unscaled[group]))
        coupled.append({**row, "base_features": base, "price": model_input, "markets": unscaled})
    by_at = {row["at"]: row for row in coupled}
    out = {}
    for start, fold in reference.items():
        a, b = map(utc_day, (start, fold["end_exclusive"]))
        hybrid = fit_models(coupled, targets, a, feature_names=WITH_MARKETS)
        candidates = []
        episodes = []
        for r in fold["forecasts"]:
            at = r["at"]
            row = by_at[at]
            buy, wait = predict(hybrid, row["price"])
            ndx = row["markets"]["nasdaq100"]
            usd = row["markets"]["broad_dollar"]
            treasury = row["markets"]["treasury_2y"]
            shot = {"at": at, "buy_forecast_usd": buy, "wait_forecast_usd": wait, "risk": r["risk"],
                    "nasdaq_cash_open": bool(ndx[-1]), "nasdaq_last_session_bps": ndx[0],
                    "dollar_last_release_bps": usd[0], "treasury_2y_last_change_bps": treasury[0],
                    "dip": dip(row), "actual_usd": row["net_usd"]}
            candidates.append((at, shot))
            if at in targets and targets[at][2] < b:
                episodes.append(row)

        def selects(row):
            return accept(row, True)

        result = {"base": evaluate(candles, candidates, selects, a, b),
                  "double_cost": paper_high_cost(candles, candidates, selects, a, b)}
        out[start] = {"end_exclusive": fold["end_exclusive"], "model": hybrid,
                      "baseline": baseline[start]["policy"], "with_markets": result,
                      "single_source_forecast_errors": single_source(coupled, independent(episodes), targets, a),
                      "forecasts": [row for _, row in candidates]}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, action="append", required=True)
    parser.add_argument("--nasdaq", type=Path)
    parser.add_argument("--treasury", type=Path, action="append", default=[])
    parser.add_argument("--h10", type=Path)
    for name in ("market-data", "reference", "baseline", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    candles = {}
    for path in args.candles:
        data = read_candles(path)
        if data.keys() & candles.keys():
            parser.error("Candle files overlap")
        candles.update(data)
    if not args.market_data.exists():
        if not all((args.nasdaq, args.treasury, args.h10)):
            parser.error("Provide official inputs to create the market dataset")
        raw = normalize(args.nasdaq, args.treasury, args.h10.glob("h10_20*.html"))
        args.market_data.write_text(json.dumps(raw, allow_nan=False))
    else:
        raw = json.loads(args.market_data.read_text())
    reference = json.loads(args.reference.read_text())
    baseline = json.loads(args.baseline.read_text())["candle_models"]["candle_shape"]
    summary = {"coverage": {name: len(records) for name, records in raw.items()},
               "replay": replay(candles, read_bars(args.candles), raw, reference, baseline)}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
