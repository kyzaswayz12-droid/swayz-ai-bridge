"""Walk-forward, long-only paper rotation across USD-quoted instruments."""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .common import CUTOFF, SPLIT, START
from .portfolios import replay, vendor_bars

# One-way illustrative fees plus friction, in basis points. USD ETF proxies are
# researched as funds in their own right, not as spot, futures or yield quotes.
COSTS = {"BTC-USD": 80, "ETH-USD": 80, "QQQ": 10, "SPY": 10, "GLD": 10,
         "SLV": 10, "USO": 10, "IEF": 10, "FXE": 10, "FXB": 10}
GROUPS = {"crypto": ("BTC-USD", "ETH-USD"), "multi_asset": tuple(COSTS)}


def scores(closes):
    """Past five-session trend class predicts the next common-session return."""
    returns = closes.pct_change(fill_method=None)
    trend = closes.pct_change(5, fill_method=None)
    predictions = {}
    for symbol in closes:
        regime = trend[symbol].gt(0).where(trend[symbol].notna())
        # Label ending today belongs to yesterday's observable regime.
        up = returns[symbol].where(regime.shift().eq(True)).expanding(30).mean()
        down = returns[symbol].where(regime.shift().eq(False)).expanding(30).mean()
        predictions[symbol] = up.where(regime.eq(True), down).where(regime.notna())
    return pd.DataFrame(predictions)


def decisions(predictions, fees):
    held = "cash"
    rows = []
    for stamp, prediction in predictions.iterrows():
        adjusted = prediction.dropna().copy()
        adjusted.loc["cash"] = 0.0
        for symbol in adjusted.index:
            if symbol != held:
                adjusted[symbol] -= fees.get(held, 0) + fees.get(symbol, 0)
        target = held if held in adjusted and adjusted[held] == adjusted.max() else adjusted.idxmax()
        rows.append({"observed": stamp.isoformat(), "prior_target": held,
                     "target": target, "estimated_advantage_over_hold":
                     float(adjusted[target] - adjusted.get(held, 0)),
                     "forecasts": prediction.dropna().to_dict()})
        held = target
    return rows


def study(directory, symbols):
    frames = {}
    for symbol in symbols:
        path = directory / (symbol + ".json")
        if json.loads(path.read_text())["symbol"] != symbol:
            raise ValueError("Instrument mismatch: " + symbol)
        frame = vendor_bars(path).dropna(subset=["open", "close"])
        frame.index = frame.index.normalize()
        if frame.index.has_duplicates or not np.isfinite(frame[["open", "close"]]).all().all():
            raise ValueError("Invalid daily series: " + symbol)
        frames[symbol] = frame
    opens = pd.concat({s: f.open for s, f in frames.items()}, axis=1, join="inner")
    closes = pd.concat({s: f.close for s, f in frames.items()}, axis=1, join="inner")
    if len(closes) < 100:
        raise ValueError("Too few common sessions")
    fees = {s: COSTS[s] / 10000 for s in symbols}
    rows = decisions(scores(closes), fees)
    weights = pd.DataFrame([{s: float(s == r["target"]) for s in symbols} for r in rows],
                           index=closes.index)
    # Two common opens after observation prevents use of an equity close
    # to trade a crypto open that already happened that calendar day.
    weights = weights.shift(2).fillna(0)
    results = {}
    for period, start, end in (("development", START, SPLIT), ("later", SPLIT, CUTOFF)):
        sample = opens.loc[(opens.index >= start) & (opens.index < end)]
        if len(sample) < 2:
            raise ValueError("Missing evaluation period: " + period)
        hold = pd.DataFrame(np.nan, index=sample.index, columns=symbols)
        hold.iloc[0] = [float(s == "BTC-USD") for s in symbols]
        balanced = hold.copy()
        balanced.iloc[0] = 1 / len(symbols)
        results[period] = {
            name: replay(sample, allocation, list(fees.values()), start, end)
            for name, allocation in (("rotation", weights), ("BTC_hold", hold),
                                     ("equal_weight_hold", balanced), ("cash", hold * 0))}
    return {"instruments": list(symbols), "results": results, "decisions": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bars", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = {name: study(args.bars, symbols) for name, symbols in GROUPS.items()}
    args.output.write_text(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
