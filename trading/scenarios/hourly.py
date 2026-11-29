"""Closed-bar BTC event screens. Entries use the open one hour after the decision."""

import numpy as np
import pandas as pd

from .common import CUTOFF, SPLIT, START, cost_factor

FIELDS = ["open", "high", "low", "close", "volume"]
HOUR = pd.Timedelta(hours=1)


def load(paths):
    chunks = []
    for path in paths:
        chunk = pd.read_csv(path, usecols=["bucket_start_seconds", *FIELDS])
        chunk.index = pd.to_datetime(
            chunk.pop("bucket_start_seconds"), unit="s", utc=True
        )
        if chunk.empty or chunk.index.has_duplicates or (chunk.index >= CUTOFF).any():
            raise ValueError(f"Empty, duplicate or reserved candles in {path.name}")
        chunks.append(chunk)
    frame = pd.concat(chunks).sort_index()
    if frame.index.has_duplicates:
        conflict = frame[frame.index.duplicated(keep=False)].groupby(level=0).nunique()
        if (conflict > 1).any().any():
            raise ValueError("Conflicting input candles")
        frame = frame[~frame.index.duplicated()]
    o, h, l, c, v = (frame[k] for k in FIELDS)
    invalid = (
        (l <= 0)
        | (v < 0)
        | (h < np.maximum(o, c))
        | (l > np.minimum(o, c))
        | ~np.isfinite(frame).all(axis=1)
        | (frame.index.floor("h") != frame.index)
    )
    if invalid.any():
        raise ValueError("Invalid OHLCV data")
    return frame.asfreq("h")


def first(mask, day):
    mask = mask.fillna(False)
    return mask & (mask.groupby(day).cumsum() == 1)


def signals(bars, *, prospective=False):
    o, h, l, c, v = (bars[k] for k in FIELDS)
    t = bars.index
    london = t.tz_convert("Europe/London")
    local_day = london.normalize()
    hour = london.hour
    weekday = london.weekday
    utc_day = t.normalize()
    daily = bars.resample("D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    )
    daily.loc[c.resample("D").count() != 24] = np.nan

    def lag_days(series):
        return pd.Series(utc_day.map(series.shift()), index=t, dtype=float)

    dh, dl = lag_days(daily.high), lag_days(daily.low)
    daily_width = daily.high - daily.low
    inside = (
        lag_days(
            (
                (daily.high < daily.high.shift()) & (daily.low > daily.low.shift())
            ).astype(float)
        )
        == 1
    )
    narrow_day = (
        lag_days((daily_width == daily_width.rolling(7).min()).astype(float)) == 1
    )
    # Right labels use the next Monday at 00:00 UTC; only fully observed weeks qualify.
    weekly = daily.high.resample("W-MON", closed="left", label="right")
    wh = weekly.max().where(weekly.count() == 7).reindex(t, method="ffill")
    width = h - l
    ret = c.pct_change(fill_method=None)
    atr = width.shift().rolling(24).mean()
    ceiling = h.shift().rolling(12).max()
    ceiling4 = h.shift().rolling(4).max()
    rolling_break = c > ceiling
    narrow = width.shift().rolling(4).max() < atr
    touches = sum(
        (abs(h.shift(k) - ceiling) <= 0.15 * atr).astype(int) for k in range(1, 13)
    )
    rising = (l.shift(1) > l.shift(2)) & (l.shift(2) > l.shift(3))
    keys = [hour, (weekday >= 5)]
    medvol = v.groupby(keys).transform(lambda x: x.shift().rolling(20).median())
    relvol = v / medvol.replace(0, np.nan)
    green = c > o
    near_high = (c - l) > 0.8 * width
    range_hi = h.where((hour >= 8) & (hour <= 9)).groupby(local_day).transform("max")
    range_n = h.where((hour >= 8) & (hour <= 9)).groupby(local_day).transform("count")
    london_elig = (weekday < 5) & (hour >= 10) & (hour <= 13) & (range_n == 2)
    london_break = first((c > range_hi) & london_elig, local_day)
    if prospective:
        # Calibrate #11 only from completed prior breakouts in the new paper stream.
        past = relvol[london_break].dropna().expanding(min_periods=20).quantile(0.75)
        cutoff = past.reindex(t, method="ffill").shift()
    else:
        cutoff = relvol[london_break & (t >= START) & (t + HOUR < SPLIT)].quantile(0.75)
        if not np.isfinite(cutoff):
            raise ValueError(
                "Need earlier London breakouts to fit the relative-volume cutoff"
            )
    on_break = c > dh
    overnight = h.where(hour < 8).groupby(local_day).transform("max")
    overnight_n = h.where(hour < 8).groupby(local_day).transform("count")
    session = (hour >= 8) & (hour <= 13) & (overnight_n >= 7)
    flat = abs(ret.shift()) < 0.001
    rising3 = (ret > 0) & (ret.shift() > 0) & (ret.shift(2) > 0)
    surge_pause = (
        (ret.shift(3) > 0.01) & (abs(ret.shift()) < 0.002) & (abs(ret.shift(2)) < 0.002)
    )
    dry = (v.shift() < v.shift(2)) & (v.shift(2) < v.shift(3))
    cumvol = v.groupby(local_day).cumsum()
    past_cum = cumvol.groupby(keys).transform(lambda x: x.shift().rolling(20).median())
    weighed = v.where(green, 0).groupby(local_day).cumsum() / cumvol.replace(0, np.nan)
    local_open = o.where(hour == 0).groupby(local_day).transform("max")
    mom = c / c.shift(3) - 1
    fri_end = c.where((weekday == 4) & (hour == 23)).ffill(limit=65)
    wick = (np.minimum(o, c) - l) > 0.55 * width
    outside = (h > h.shift()) & (l < l.shift())
    # Timestamps denote opens. 07:00-08:00 is known at 08:00.
    asia = (hour == 7) & (weekday < 5)
    friday = (hour == 16) & (weekday < 5) & (mom > 0)
    monday = (hour == 8) & (weekday == 0)
    afternoon = (
        (hour >= 12)
        & (hour <= 14)
        & (c.shift(2) > local_open)
        & (abs(ret.shift()) < 0.002)
    )
    # A pivot is only known two bars after its extreme. These compact masks use
    # two separated three-hour troughs and three separated three-hour peaks.
    trough1, trough2 = l.shift(7).rolling(3).min(), l.shift(1).rolling(3).min()
    ridge = h.shift(4).rolling(3).max()
    double = (abs(trough1 - trough2) < 0.25 * atr) & (ridge > trough1 + atr)
    breakout = (c > ridge) & (c.shift() <= ridge)
    left, head, right = (
        h.shift(9).rolling(3).max(),
        h.shift(5).rolling(3).max(),
        h.shift(1).rolling(3).max(),
    )
    neck = (l.shift(8) + l.shift(4)) / 2
    pattern = (head > np.maximum(left, right) + 0.5 * atr) & (
        abs(left - right) < 0.5 * atr
    )
    neck_break = (c < neck) & (c.shift() >= neck)
    heavier = v.shift(1).rolling(3).sum() > v.shift(7).rolling(3).sum()
    ordinary = c.notna()
    # Boolean masks pick the treatment and its comparator; both use identical exit clocks.
    masks = {
        1: (on_break, (c <= dh) & dh.notna()),
        2: (session & (c > overnight), session & (c <= overnight)),
        3: ((c > ceiling4) & narrow, (c > ceiling4) & ~narrow),
        4: (on_break & inside, on_break & ~inside),
        5: (rolling_break & rising, rolling_break & ~rising),
        6: (rolling_break & (touches >= 3), rolling_break & (touches == 1)),
        7: ((c.shift() > ceiling.shift()) & (c > ceiling.shift()), rolling_break),
        8: (c > wh, c <= wh),
        9: ((c - ceiling) > 0.5 * atr, rolling_break),
        10: (on_break & narrow_day, on_break & ~narrow_day),
        11: (london_break & (relvol >= cutoff), london_break & (relvol < cutoff)),
        12: (
            flat & (c > h.shift()) & (relvol.shift() >= 1.5),
            flat & (c > h.shift()) & (relvol.shift() < 1.5),
        ),
        13: (
            rising3 & (v > v.shift()) & (v.shift() > v.shift(2)),
            rising3 & (v < v.shift()) & (v.shift() < v.shift(2)),
        ),
        14: (near_high & (relvol >= 1.5), near_high & (relvol < 1.5)),
        15: (
            surge_pause & (c > h.shift().rolling(2).max()) & dry,
            surge_pause & (c > h.shift().rolling(2).max()) & ~dry,
        ),
        16: (
            (hour == 11) & (c > local_open) & (cumvol > 1.5 * past_cum),
            (hour == 11) & (c > local_open) & (cumvol <= 1.5 * past_cum),
        ),
        18: (
            (hour >= 4) & (c < ceiling) & (c > ceiling - atr) & (weighed > 0.7),
            (hour >= 4)
            & (c < ceiling)
            & (c > ceiling - atr)
            & weighed.between(0.4, 0.6),
        ),
        19: (
            (weekday == 5) & rolling_break & (relvol > 1.5),
            (weekday == 5) & rolling_break & (relvol <= 1.5),
        ),
        21: (asia & (c > local_open), asia & (c <= local_open)),
        25: (afternoon & (c > h.shift()), afternoon & (c <= h.shift())),
        27: (friday & (weekday == 4), friday & (weekday < 4)),
        28: (monday & (c > fri_end) & (local_open > fri_end), monday & (c <= fri_end)),
        31: ((l < dl) & (c > dl), (l < dl) & (c <= dl)),
        32: ((h > dh) & (c < dh), (h > dh) & (c < dh)),
        33: (breakout & double, breakout & ~double),
        34: (neck_break & pattern, neck_break & ~pattern),
        40: (breakout & double & (trough2 >= trough1) & heavier, breakout & ~double),
        35: (outside & green & near_high, ~outside & green & near_high),
        36: (
            (c > h.shift()) & wick.shift(fill_value=False),
            (c > h.shift()) & ~wick.shift(fill_value=False),
        ),
        39: (ret < ret.shift().rolling(24 * 60).quantile(0.01), ordinary),
    }
    feature = pd.DataFrame(
        {
            "move24": c.pct_change(24, fill_method=None),
            "vol24": ret.rolling(24).std(),
            "relvol": relvol,
            "move3": mom,
        },
        index=t,
    )
    return masks, feature, cutoff


def observations(bars, fee, friction):
    masks, features, threshold = signals(bars)
    t = bars.index
    local = t.tz_convert("Europe/London")
    day = local.normalize()
    # Prices and the path from signal through exit must be available.
    complete = bars.close.notna().astype(int).cumsum()
    rows = []
    for scenario, (signal, control) in masks.items():
        exit_at = t + 4 * HOUR
        if scenario in (2, 11, 21):
            end_hour = 12 if scenario == 21 else 16
            exit_at = (
                (local.tz_localize(None).normalize() + end_hour * HOUR)
                .tz_localize("Europe/London")
                .tz_convert("UTC")
            )
        entry = t + 2 * HOUR
        valid_clock = (
            (exit_at > entry)
            & (exit_at.tz_convert("Europe/London").normalize() == day)
            & (t >= START)
            & features.notna().all(axis=1)
        )
        end_count = complete.reindex(exit_at).to_numpy()
        continuous = (end_count - complete.to_numpy()) == (exit_at - t) / HOUR
        lookback_valid = bars.close.rolling(25).count() == 25
        for arm, pick in (("signal", signal), ("control", control)):
            selected = first(pick & valid_clock & lookback_valid, day)
            at = t[selected]
            leg_in, leg_out = (
                bars.open.reindex(entry[selected]).to_numpy(),
                bars.open.reindex(exit_at[selected]).to_numpy(),
            )
            ratio = leg_out / leg_in
            marked = features.loc[at].copy()
            marked["id"], marked["arm"] = scenario, arm
            marked["decision"], marked["entry"], marked["exit"] = (
                at + HOUR,
                entry[selected],
                exit_at[selected],
            )
            marked["gross_bps"] = (ratio - 1) * 10000
            marked["net_bps"] = (ratio * cost_factor(fee, friction) - 1) * 10000
            if scenario == 39 and arm == "control":
                # Staying flat is compared on the signal timestamps below.
                continue
            if scenario == 32 and arm == "signal":
                # This is a sell-now vs sell-later comparison on an existing long.
                # Exit notional including one identical sell fee cancels in the ratio.
                marked["gross_bps"] = marked["net_bps"] = 0.0
            elif scenario == 34:
                marked["gross_bps"] = marked["net_bps"] = (1 / ratio - 1) * 10000
            elif scenario == 32:
                marked["net_bps"] = marked["gross_bps"]
            marked.loc[~continuous[selected], ["gross_bps", "net_bps"]] = np.nan
            marked["coverage"] = np.where(
                continuous[selected], "complete", "missing_path"
            )
            rows.append(marked)
            if scenario == 39 and arm == "signal":
                cash = marked.copy()
                cash["arm"] = "control"
                cash.loc[cash.coverage == "complete", ["gross_bps", "net_bps"]] = 0.0
                rows.append(cash)
    return pd.concat(rows, ignore_index=True), threshold
