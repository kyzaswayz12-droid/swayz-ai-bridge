"""Intraday cross-market price studies. Vendor bars are indicative."""

import json
import numpy as np
import pandas as pd

from .common import CUTOFF, cost_factor, summary
from .portfolios import vendor_bars

H = pd.Timedelta(hours=1)
Q = pd.Timedelta(minutes=15)


def quarter_bars(path):
    raw = pd.read_csv(path)
    raw.index = pd.to_datetime(raw.pop("bucket_start_seconds"), unit="s", utc=True)
    if (
        raw.index.has_duplicates
        or (raw.index >= CUTOFF).any()
        or (raw.index.floor("15min") != raw.index).any()
    ):
        raise ValueError("Invalid or reserved 15-minute interval")
    f = raw.sort_index().asfreq("15min")
    if (
        (f.low <= 0)
        | (f.high < np.maximum(f.open, f.close))
        | (f.low > np.minimum(f.open, f.close))
        | (f.volume < 0)
    ).any():
        raise ValueError("Invalid bars")
    return f


def cross_study(directory, btc_path, fee, friction):
    btc = quarter_bars(btc_path)
    series = {
        json.loads(f.read_text())["symbol"]: vendor_bars(f)
        for f in directory.glob("*.json")
    }
    # Only complete, contiguous hourly bars enter; indices denote signal availability.
    hourly = {}
    for name, frame in series.items():
        covered = frame.index.to_series().shift(-1).sub(frame.index.to_series()) == H
        f = frame.loc[covered].dropna(subset=["open", "close"]).copy()
        f.index = f.index + H
        hourly[name] = f
    out = {}

    def btc_out(at, side=1):
        later = pd.DatetimeIndex(at).ceil("15min") + Q
        prices = btc.open
        entry, ex = (
            prices.reindex(later).to_numpy(),
            prices.reindex(later + H).to_numpy(),
        )
        valid = btc.close.notna().rolling(5).sum().reindex(later + H).to_numpy() == 5
        ratio = np.where(valid, ex / entry, np.nan)
        if np.isscalar(side) and side == 1:
            return (ratio * cost_factor(fee, friction) - 1) * 10000
        return (
            np.asarray(side) * (ratio - 1) * 10000
        )  # directional gross diagnostic only

    def record(sid, key, a, b, value, measure):
        a, b = a.fillna(False), b.fillna(False)
        rv = pd.Series(value, index=a.index)
        out.setdefault(str(sid), {})[key] = {
            "measure": measure,
            "signal": summary(rv[a]),
            "control": summary(rv[b]),
            "signal_unpriced": int(rv[a].isna().sum()),
            "control_unpriced": int(rv[b].isna().sum()),
        }

    def history(symbol, field, times):
        # Last fully closed external bar, never older than one hour.
        x = hourly[symbol][field]
        return x.reindex(
            times, method="ffill", tolerance=H - pd.Timedelta(microseconds=1)
        )

    def ret(symbol):
        f = hourly[symbol]
        return f.close / f.open - 1

    def matched(symbol, idx):
        return ret(symbol).reindex(
            idx, method="ffill", tolerance=H - pd.Timedelta(microseconds=1)
        )

    def btc_move(times):
        at = pd.DatetimeIndex(times).floor("15min")
        return pd.Series(
            btc.close.reindex(at - Q).to_numpy()
            / btc.close.reindex(at - Q - H).to_numpy()
            - 1,
            index=times,
        )

    def same_asset(symbol, at):
        # Input indices label closed bars. Hypothetical entry one full hour later.
        f = series[symbol]
        return (
            f.open.reindex(at + 2 * H).to_numpy() / f.open.reindex(at + H).to_numpy()
            - 1
        ) * 10000

    for sid, symbol in (
        (61, "QQQ"),
        (62, "SOXX"),
        (63, "UUP"),
        (64, "^TNX"),
        (66, "ETH-USD"),
        (69, "MARA"),
    ):
        a = ret(symbol)
        idx = a.index
        bm = btc_move(idx)
        outcome = btc_out(idx)
        eligible = a.notna() & bm.notna()
        if sid == 61:
            sig = (a > 0.003) & (abs(bm) < 0.001)
            ref = (abs(a) < 0.001) & (abs(bm) < 0.001)
        elif sid == 62:
            nas = matched("QQQ", idx)
            sig = (a > nas + 0.002) & (nas > 0)
            ref = (a <= nas + 0.002) & (nas > 0)
        elif sid == 63:
            base = bm > 0.003
            sig = base & (a < -0.001)
            ref = base & (abs(a) < 0.001)
        elif sid == 64:
            sig = abs(a) > 0.008
            ref = abs(a) < 0.002
            outcome = btc_out(idx, np.sign(bm))
        elif sid == 66:
            f = hourly[symbol]
            prior = f.high.shift().rolling(6).max()
            sig = (f.close > prior) & (abs(bm) < 0.001)
            ref = (f.close <= prior) & (abs(bm) < 0.001)
        else:
            miners = pd.concat(
                [matched(s, idx) for s in ("MARA", "RIOT", "CLSK")], axis=1
            ).mean(axis=1, skipna=False)
            nas = matched("QQQ", idx)
            sig = miners > nas + 0.005
            ref = abs(miners - nas) < 0.002
        record(
            sid,
            symbol,
            eligible & sig,
            eligible & ref,
            outcome,
            "BTC one-hour net bps"
            if sid != 64
            else "directional gross continuation bps",
        )
    idx = hourly["BTC-USD"].index
    bm = btc_move(idx)
    basket = pd.concat(
        [matched(s, idx) for s in ("ETH-USD", "SOL-USD", "LTC-USD", "XRP-USD")], axis=1
    )
    broad = (basket > 0).sum(axis=1) >= 3
    base = (bm > 0.003) & basket.notna().all(axis=1)
    record(
        67,
        "four-asset basket",
        base & broad,
        base & ~broad,
        btc_out(idx),
        "BTC one-hour net bps",
    )
    # FX and USD series use r(BTC/GBP) + r(GBP/USD) in log space.
    fx = matched("GBPUSD=X", idx)
    gbp = matched("BTC-GBP", idx)
    res = np.log1p(gbp) + np.log1p(fx)
    base = (gbp > 0.002) & fx.notna()
    record(
        70,
        "BTC-GBP",
        base & (res > 0.002),
        base & (res <= 0.002),
        btc_out(idx),
        "USD BTC continuation net bps",
    )

    gold = hourly["GLD"]
    idx = gold.index
    gm = ret("GLD")
    bm = btc_move(idx)
    eligible = (gm > 0) & (bm > 0)
    gr = same_asset("GLD", idx)
    # Align both legs to the same executable clock for cross-asset ranking.
    br = (
        btc.open.reindex(idx + 2 * H).to_numpy() / btc.open.reindex(idx + H).to_numpy()
        - 1
    ) * 10000
    excess = np.where(gm > bm, gr, br) - (gr + br) / 2
    paired = eligible.to_numpy() & np.isfinite(gr) & np.isfinite(br)
    out["65"] = {
        "GLD and BTC": {
            "measure": "gross returns over identical entry/exit clocks",
            "signal": summary(np.where(gm > bm, gr, br)[paired]),
            "control": summary(((gr + br) / 2)[paired]),
            "paired_difference": summary(excess[paired]),
            "unpriced": int(eligible.sum() - paired.sum()),
        }
    }
    silver = hourly["SLV"]
    idx = silver.index
    gm = matched("GLD", idx)
    sm = ret("SLV")
    gold_jump = gm.shift() > 0.003
    confirming = (sm > 0) & (sm.shift() < gm.shift())
    record(
        82,
        "SLV with GLD",
        gold_jump & confirming,
        ~gold_jump & confirming,
        same_asset("SLV", idx),
        "silver gross bps; spread confirmation unavailable",
    )

    # Actual observed US equity sessions anchor crypto clock tests, including shortened sessions.
    spy = series["SPY"]
    usdate = spy.index.tz_convert("America/New_York").date
    for_sid = {k: [] for k in (22, 23, 24, 26, 30, 68, 86, 88, 89)}
    sectors = [
        "XLK",
        "XLE",
        "XLF",
        "XLV",
        "XLI",
        "XLP",
        "XLU",
        "XLY",
        "XLB",
        "XLRE",
        "XLC",
    ]

    def val(frame, ts, field):
        return frame[field].get(ts, np.nan)

    for day, group in spy.groupby(usdate):
        start = group.index[0]
        if (
            start.tz_convert("America/New_York").strftime("%H:%M") != "09:30"
            or len(group) < 4
        ):
            continue
        ld = start.tz_convert("Europe/London").normalize() + 8 * H
        at = start + 2 * Q
        previous = val(btc, start, "open")
        london_open = val(btc, ld, "open")
        current = val(btc, at - Q, "close")
        if min(previous, london_open, current) > 0:
            move = current / previous - 1
            for sid, base, treat in (
                (22, previous > london_open, current > previous),
                (23, previous < london_open, current > london_open),
                (24, True, abs(move) > 0.002),
            ):
                if base:
                    outcome = (
                        btc_out([at])[0]
                        if sid != 24
                        else btc_out([at], np.sign(move))[0]
                    )
                    for_sid[sid].append((at, treat, outcome))
        # Compare observed volume after the US open against fixed 14:30 London on mismatch days.
        fixed = ld.normalize() + 14 * H + 2 * Q
        if fixed != start:
            va = btc.volume.reindex([start, start + Q]).sum(min_count=2)
            vb = btc.volume.reindex([fixed, fixed + Q]).sum(min_count=2)
            if vb > 0:
                for_sid[30].append((at, True, (va / vb - 1) * 10000))
        if len(group) == 7:
            at = start + 6 * H
            eq = val(spy, at - H, "close") / val(spy, at - H, "open") - 1
            bmove = btc_move([at]).iloc[0]
            if bmove > 0:
                end = start + 6 * H + 2 * Q
                ratio = val(btc, end, "open") / val(btc, at + Q, "open")
                for_sid[26].append(
                    (at, eq > 0, (ratio * cost_factor(fee, friction) - 1) * 10000)
                )
        at = start + H
        eq = group.close.iloc[0] / group.open.iloc[0] - 1
        priorhi = btc.loc[start - H : start - Q, "high"].max()
        hold = val(btc, at - Q, "close") > priorhi
        if hold:
            for_sid[68].append((at, eq < -0.003, btc_out([at])[0]))
        # Cross-sectional ranks use only the first completed US hour. Mark from the
        # following full-hour open to the last bar open, avoiding a close-auction fill.
        buy = start + 2 * H
        sell = group.index[-1]
        if sell <= buy:
            continue

        def multiple(sym, entry=buy):
            f = series[sym]
            return val(f, sell, "open") / val(f, entry, "open")

        ranks = {
            s: val(series[s], start, "close") / val(series[s], start, "open")
            for s in sectors
        }
        if all(np.isfinite(list(ranks.values()))):
            leader = max(ranks, key=ranks.get)
            for_sid[86].append(
                (buy, True, (multiple(leader) - multiple("SPY")) * 10000)
            )
        delayed_buy = start + 3 * H
        if sell <= delayed_buy:
            continue
        for s in ("AAPL", "MSFT", "NVDA"):
            f = series[s]
            high = val(f, start, "high")
            later_close = val(f, start + H, "close")
            sec = (
                val(series["XLK"], start + H, "close")
                / val(series["XLK"], start + H, "open")
                - 1
            )
            if later_close > high and np.isfinite(sec):
                for_sid[88].append(
                    (
                        delayed_buy,
                        abs(sec) < 0.001,
                        (multiple(s, delayed_buy) - multiple("XLK", delayed_buy))
                        * 10000,
                    )
                )
            prev = f.loc[f.index < start, "close"].tail(1)
            volumes = f.loc[
                (f.index < start) & (f.index.tz_convert("America/New_York").hour == 9),
                "volume",
            ].tail(20)
            if (
                len(prev)
                and len(volumes) == 20
                and val(f, start, "open") > prev.iloc[0] * 1.005
            ):
                strong = (
                    val(f, start, "volume") > 1.5 * volumes.median()
                    and later_close > high
                )
                for_sid[89].append(
                    (delayed_buy, strong, (multiple(s, delayed_buy) - 1) * 10000)
                )
    for sid, rows in for_sid.items():
        frame = pd.DataFrame(rows, columns=["at", "treatment", "value"])
        out[str(sid)] = {
            "session_events": {
                "signal": summary(frame.loc[frame.treatment == True, "value"]),
                "control": summary(frame.loc[frame.treatment == False, "value"]),
                "measure": {
                    24: "gross directional bps",
                    30: "actual versus fixed open volume difference bps",
                    86: "gross excess versus SPY",
                    88: "gross excess versus XLK",
                    89: "gross stock move bps",
                }.get(sid, "BTC net bps"),
            }
        }
    for sid, symbol in ((81, "GC=F"), (83, "CL=F"), (84, "GBPUSD=X")):
        f = series[symbol]
        l = f.index.tz_convert("Europe/London")
        grouped = f.groupby(l.normalize())
        results = []
        for _, g in grouped:
            hrs = g.index.tz_convert("Europe/London").hour
            start_h, end_h = (8, 13) if sid in (81, 83) else (0, 8)
            morning = g[(hrs >= start_h) & (hrs < end_h)]
            window = g[(hrs >= end_h) & (hrs <= end_h + 2)]
            if len(morning) < end_h - start_h - 1 or window.empty:
                continue
            bar = window.iloc[0]
            if sid == 83:
                agree = (
                    morning.close.iloc[-1] > morning.open.iloc[0]
                    and bar.close > bar.open
                )
            else:
                agree = bar.close > morning.high.max()
            clock = window.index[0]
            result = val(g, clock + 3 * H, "open") / val(g, clock + 2 * H, "open") - 1
            results.append((clock, agree, result * 10000))
        f = pd.DataFrame(results, columns=["at", "treatment", "value"])
        out[str(sid)] = {
            symbol: {
                "measure": "indicative gross bps; continuous futures or indicative FX, executable quotes required",
                "signal": summary(f.loc[f.treatment == True, "value"]),
                "control": summary(f.loc[f.treatment == False, "value"]),
            }
        }
    return {
        "scenarios": out,
        "data": "January 2025 through August 2026, finalized bars, unadjusted intraday prices; gross price screens for noncrypto instruments. Hour bars ending at a session boundary are excluded from the closed-hour predictor panel.",
    }
