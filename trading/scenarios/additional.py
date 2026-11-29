"""Research on calendar effects, paired assets and observed release windows."""

import json
import numpy as np
import pandas as pd

from .common import CUTOFF, START, SPLIT, summary
from .cross import quarter_bars
from .portfolios import vendor_bars, trend, scheduled, replay


def additional(daily, quarter, releases, real_yield, costs):
    bars = quarter_bars(quarter)
    out = {}

    def pairs(sid, rows, unit):
        a = (
            pd.DataFrame(rows, columns=["signal", "comparator"])
            .replace([np.inf, -np.inf], np.nan)
            .dropna()
        )
        out[str(sid)] = {
            "measurement": unit,
            "signal": summary(a.signal),
            "control": summary(a.comparator),
            "paired_difference": summary(a.signal - a.comparator),
        }

    # Month-end price/volume proxy; this does not infer aggressor side.
    spy = vendor_bars(daily / "SPY.json").index.tz_convert("America/New_York")
    sessions = pd.Series(spy.date, index=spy.tz_localize(None).to_period("M"))
    monthends = set(sessions.groupby(level=0).last())
    allowed = set(spy.date)
    actual, ordinary = [], []
    for d, g in bars.groupby(bars.index.tz_convert("America/New_York").date):
        if d not in allowed:
            continue
        hh = g.index.tz_convert("America/New_York")
        pre = g[(hh.hour >= 12) & (hh.hour < 15)]
        post = g[(hh.hour == 15)]
        if len(pre) != 12 or len(post) != 4 or pre.volume.sum() <= 0:
            continue
        buyshare = pre.volume.where(pre.close > pre.open, 0).sum() / pre.volume.sum()
        if buyshare > 0.7 or buyshare < 0.3:
            outcome = (
                np.sign(buyshare - 0.5)
                * (post.close.iloc[-1] / post.open.iloc[1] - 1)
                * 10000
            )
            (actual if d in monthends else ordinary).append(outcome)
    out["29"] = {
        "measurement": "gross directional price proxy, candle-signed volume rather than aggressor prints",
        "signal": summary(actual),
        "control": summary(ordinary),
    }

    early, delayed = [], []
    presser = []
    for release in json.loads(releases.read_text()):
        at = pd.Timestamp(release["available_at_utc"])
        if at >= CUTOFF or at < START:
            continue
        t = int(at.timestamp())
        prices = {r[0]: r[3] for r in release["data"] if r[0] < CUTOFF.timestamp()}
        if not all(t + x * 60 in prices for x in (0, 5, 10, 30, 35, 60, 65, 90)):
            continue
        initial = np.sign(prices[t + 300] / prices[t] - 1)
        if release["kind"] == "cpi":
            # Signal uses first move. Wait until the next 5-minute bar to avoid
            # equating a just-observed close with a guaranteed execution.
            early.append(initial * (prices[t + 5400] / prices[t + 600] - 1) * 10000)
            delayed.append(initial * (prices[t + 5400] / prices[t + 2100] - 1) * 10000)
        elif release["kind"] == "fomc":
            second = np.sign(prices[t + 3600] / prices[t + 1800] - 1)
            if second * initial < 0:
                ret = (prices[t + 5400] / prices[t + 3900] - 1) * 10000
                presser.append((second * ret, initial * ret))
    pairs(
        74,
        presser,
        "gross directional bps after statement and scheduled press-conference window; speech timestamps unverified",
    )
    pairs(
        80,
        list(zip(early, delayed)),
        "gross directional bps, observe at +5/+30 minutes, enter at +10/+35, common +90 exit; spread unavailable",
    )

    raw = vendor_bars(daily / "GLD.json")
    silver = vendor_bars(daily / "SLV.json")
    both = pd.concat(
        {"gold": raw.close, "silver": silver.close}, axis=1, join="inner"
    ).dropna()
    op = pd.concat({"gold": raw.open, "silver": silver.open}, axis=1).reindex(
        both.index
    )
    ratio = np.log(both.gold / both.silver)
    z = (ratio - ratio.shift().rolling(60).mean()) / ratio.shift().rolling(60).std()
    spread = (
        op.silver.shift(-7) / op.silver.shift(-2)
        - op.gold.shift(-7) / op.gold.shift(-2)
    ) * 5000
    spread = spread * np.sign(z)
    out["90"] = {
        "measurement": "GLD/SLV market-neutral price screen, five sessions, gross per combined legs; borrow and financing unverified",
        "signal": summary(spread[abs(z) > 2]),
        "control": summary(spread[abs(z) < 0.5]),
    }

    rates = pd.read_csv(real_yield)
    idx = pd.to_datetime(rates.iloc[:, 0], utc=True)
    y = pd.Series(
        pd.to_numeric(rates.iloc[:, 1], errors="coerce").to_numpy(), index=idx
    ).dropna()
    gold = raw.copy()
    gold.index = gold.index.normalize()
    # Conservative availability lag; latest historical vintage, not a vintage validation.
    y = y.reindex(gold.index).ffill(limit=3).shift(2)
    filt = y < y.shift(20)
    base = trend(gold.close)
    out["97"] = {
        "measurement": "GLD with 10-year real-yield filter; lagged observations from a current historical vintage"
    }
    for name, start, end in (("earlier", START, SPLIT), ("later", SPLIT, CUTOFF)):
        op = gold[["open"]].set_axis(["GLD"], axis=1)
        out["97"][name] = {
            arm: replay(
                op,
                scheduled(values.to_frame("GLD")),
                [costs["fund"] / 10000],
                start,
                end,
            )
            for arm, values in (("signal", base * filt), ("control", base))
        }
    return {"scenarios": out}
