"""Daily, self-financing long/cash research on a common calendar."""

import json

import numpy as np
import pandas as pd

from .common import CUTOFF, SPLIT, START


def vendor_bars(path):
    pack = json.loads(path.read_text())
    data = pack["data"]
    idx = pd.to_datetime(data["timestamp"], unit="s", utc=True)
    frame = pd.DataFrame(data["indicators"]["quote"][0], index=idx)
    frame = frame.loc[frame.index < CUTOFF].sort_index()
    if frame.index.has_duplicates:
        raise ValueError(f"Duplicate bars in {path.name}")
    if "adjclose" in data["indicators"]:
        adj = pd.Series(
            data["indicators"]["adjclose"][0]["adjclose"], index=idx
        ).reindex(frame.index)
        # Back-adjustment is used only in scale-invariant price relatives.
        factor = adj / frame.close
        frame["open"], frame["close"] = frame.open * factor, adj
    if ((frame.open <= 0) | (frame.close <= 0)).any():
        raise ValueError(f"Invalid price in {path.name}")
    return frame


def replay(opens, target, fees, start, end):
    prices = opens.loc[(opens.index >= start) & (opens.index < end)]
    if len(prices) < 2:
        return {"sessions": len(prices)}
    risky = np.zeros(len(opens.columns))
    cash, turnover, changes = 1.0, 0.0, 0
    wealth = []
    for index, (stamp, row) in enumerate(prices.iterrows()):
        equity = cash + risky.sum()
        target_row = target.loc[stamp].to_numpy(dtype=float)
        if index == len(prices) - 1:
            target_row = np.zeros(len(risky))
        if np.isfinite(target_row).all():
            if (target_row < 0).any() or target_row.sum() > 1.00000001:
                raise ValueError("Invalid portfolio weights")
            # Solve for invested notional after commissions on the actual trades.
            post = equity
            for _ in range(12):
                post = equity - np.dot(np.abs(target_row * post - risky), fees)
            orders = np.abs(target_row * post - risky)
            if orders.sum() > 1e-9:
                changes += 1
            turnover += orders.sum() / equity
            risky = target_row * post
            cash = post - risky.sum()
        wealth.append(cash + risky.sum())
        if index + 1 < len(prices):
            risky *= prices.iloc[index + 1].to_numpy() / row.to_numpy()
    curve = np.array([1.0, *wealth])
    return {
        "sessions": len(prices),
        "total_net_pct": round((curve[-1] - 1) * 100, 3),
        "max_drawdown_pct": round(
            (1 - (curve / np.maximum.accumulate(curve)).min()) * 100, 3
        ),
        "turnover_x_equity": round(turnover, 3),
        "rebalance_events": changes,
    }


def trend(close):
    return (
        (close > close.rolling(200).mean())
        .astype(float)
        .where(close.rolling(200).count() == 200)
    )


def scheduled(target, monthly=False):
    # A close from day t may be followed by a near-simultaneous UTC crypto open.
    # Execute on the second subsequent common session open for every instrument.
    if monthly:
        months = target.index.tz_localize(None).to_period("M")
        # Decide on the first session of a new month using the previous close.
        shifted = target.shift()
        first = ~months.duplicated()
        shifted.loc[~first] = np.nan
        return shifted.shift()
    return target.shift(2)


def daily_study(
    directory, costs, basket=None, crypto_symbols=("BTC-USD", "ETH-USD"), overrides=None
):
    overrides = overrides or {}

    def fee(symbol):
        return (
            overrides.get(
                symbol, costs["crypto" if symbol in crypto_symbols else "fund"]
            )
            / 10000
        )

    out = {}
    market = {}
    for f in sorted(directory.glob("*.json")):
        symbol = json.loads(f.read_text())["symbol"]
        frame = vendor_bars(f).dropna(subset=["open", "close"])
        frame.index = frame.index.normalize()
        market[symbol] = frame

    def evaluate(sid, universe, opens, target, baseline, rates):
        target = target.reindex(opens.index)
        baseline = baseline.reindex(opens.index)
        result = {}
        for name, start, end in (("earlier", START, SPLIT), ("later", SPLIT, CUTOFF)):

            def run(weights):
                # Each reporting window starts in cash. Use the last known target
                # on its first open if the simulated policy already has a position.
                selected = weights.copy()
                dates = opens.index[(opens.index >= start) & (opens.index < end)]
                if len(dates):
                    selected.loc[dates[0]] = weights.ffill().loc[dates[0]].fillna(0.0)
                return replay(opens, selected, rates, start, end)

            result[name] = {"policy": run(target), "comparator": run(baseline)}
        out.setdefault(str(sid), {})[universe] = result

    for symbol, frame in market.items():
        op = frame[["open"]].set_axis([symbol], axis=1)
        c = frame.close
        baseline = pd.DataFrame(np.nan, index=op.index, columns=[symbol])
        baseline.iloc[0] = 1.0
        long = trend(c)
        up20 = c > c.shift().rolling(20).max()
        down10 = c < c.shift().rolling(10).min()
        breakout = (
            pd.Series(np.nan, index=c.index).mask(up20, 1.0).mask(down10, 0.0).ffill()
        )
        center = c.rolling(200).mean()
        hysteresis = (
            pd.Series(np.nan, index=c.index)
            .mask(c > center * 1.02, 1.0)
            .mask(c < center, 0.0)
            .ffill()
        )
        scale = (
            0.15
            / (
                c.pct_change(fill_method=None).rolling(30).std()
                * np.sqrt(365 if symbol in crypto_symbols else 252)
            )
        ).clip(upper=1)
        rate = fee(symbol)

        def weights(series, monthly=False):
            return scheduled(series.to_frame(symbol), monthly)

        for sid, selection, base in (
            (91, weights(breakout), baseline),
            (92, weights(long, True), baseline),
            (94, weights(long * scale), weights(long)),
            (95, weights(hysteresis), weights(long)),
        ):
            evaluate(sid, symbol, op, selection, base, [rate])
        if symbol == "BTC-USD":
            # Fixed, deliberately simple prospective estimate for the switch decision.
            expected = c.pct_change(60, fill_method=None) / 3
            threshold = 2 * rate
            policy = (
                pd.Series(np.nan, index=c.index)
                .mask(expected > threshold, 1.0)
                .mask(expected < -threshold, 0.0)
                .ffill()
            )
            evaluate(100, symbol, op, weights(policy, True), baseline, [rate])
    symbols = (
        list(basket)
        if basket
        else [s for s in ("BTC-USD", "GLD", "SPY") if s in market]
    )
    if not symbols:
        symbols = sorted(market)
    if (
        not symbols
        or len(symbols) != len(set(symbols))
        or not set(symbols) <= market.keys()
    ):
        raise ValueError("Supply distinct available basket instruments")
    allocations = len(symbols)
    op = pd.concat({s: market[s].open for s in symbols}, axis=1, join="inner").dropna()
    cp = pd.concat({s: market[s].close for s in symbols}, axis=1, join="inner").reindex(
        op.index
    )
    rank = cp.pct_change(63, fill_method=None)
    leaders = rank.eq(rank.max(axis=1), axis=0) & (rank > 0)
    rotation = leaders.div(leaders.sum(axis=1).clip(lower=1), axis=0)
    equal = pd.DataFrame(1 / allocations, index=op.index, columns=symbols)
    rates = [fee(s) for s in symbols]
    for sid, weight in ((93, rotation), (99, trend(cp) / allocations)):
        evaluate(
            sid,
            " + ".join(symbols),
            op,
            scheduled(weight, True),
            scheduled(equal, True),
            rates,
        )
    return {
        "one_way_cost_bps": costs,
        "instrument_fees_bps": {s: fee(s) * 10000 for s in market},
        "scenarios": out,
        "method": "Adjusted daily prices, two-session causal lag, cash earns zero. All symbols illustrative. Portfolio equity starts at one per window. Daily close signals trade at subsequent opens.",
    }
