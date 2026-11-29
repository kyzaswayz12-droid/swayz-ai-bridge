"""Measure bid-depth recoveries after trades cross two previously displayed bids."""

from datetime import date
import numpy as np
import pandas as pd

from .common import CUTOFF, cost_factor, summary
from .micro import SECOND, seconds


def walk(frame, side, size):
    left = np.full(len(frame), size, dtype=float)
    value = np.zeros(len(frame))
    for level in range(5):
        qty = frame[f"{side}[{level}].amount"].to_numpy()
        price = frame[f"{side}[{level}].price"].to_numpy()
        used = np.minimum(left, qty)
        value += used * price
        left -= used
    return pd.Series(
        np.where(left <= size * 1e-10, value / size, np.nan), index=frame.index
    )


def depth_study(depth_dir, trades_dir, sizes, fees):
    if not sizes or not all(np.isfinite(n) and n > 0 for n in sizes):
        raise ValueError("Expected positive order quantities")
    for fee in fees.values():
        cost_factor(fee, 0)
    results = []
    for path in sorted(depth_dir.glob("*.csv.gz")):
        venue, stamp = path.name.removesuffix(".csv.gz").split("-", 1)
        day = date.fromisoformat(stamp)
        if day >= CUTOFF.date():
            continue
        trade_path = trades_dir / path.name
        if not trade_path.is_file():
            continue
        chunks = []
        last = 0
        for part in pd.read_csv(path, chunksize=100_000):
            times = part.local_timestamp
            if (
                not times.is_monotonic_increasing
                or times.iloc[0] < last
                or not part.exchange.eq(venue).all()
            ):
                raise ValueError("Depth timestamps or venue mismatch")
            if not part.symbol.eq(
                {"coinbase": "BTC-USD", "kraken": "XBT/USD"}[venue]
            ).all():
                raise ValueError("Depth symbol mismatch")
            last = times.iloc[-1]
            chunks.append(
                part.groupby(times // SECOND + 1, sort=False)
                .tail(1)
                .drop(columns=["symbol", "exchange", "timestamp"])
            )
        q = pd.concat(chunks, ignore_index=True)
        q = q.set_index(q.local_timestamp // SECOND + 1)
        prints = seconds(trade_path, day, venue, False)
        q = q.loc[~q.index.duplicated(keep="last")].reindex(prints.index).ffill(limit=2)
        good = q.index * SECOND - q.local_timestamp <= 2 * SECOND
        asks = q[[f"asks[{i}].price" for i in range(5)]].to_numpy()
        bids = q[[f"bids[{i}].price" for i in range(5)]].to_numpy()
        amounts = q.filter(regex=r"\.amount$").to_numpy()
        good &= (
            (asks[:, 0] > bids[:, 0])
            & (bids[:, -1] > 0)
            & (np.diff(asks) > 0).all(1)
            & (np.diff(bids) < 0).all(1)
            & (amounts > 0).all(1)
        )
        q = q.where(good)
        bid = q["bids[0].price"]
        second = q["bids[1].price"]
        depth = q[[f"bids[{i}].amount" for i in range(5)]].sum(axis=1, min_count=5)
        swept = (
            (prints.sell_min <= second.shift())
            & (bid < second.shift())
            & (prints.sell > 0)
        )
        check = (
            swept.shift(5, fill_value=False) & depth.notna() & depth.shift(6).notna()
        )
        rebuilt = (depth >= depth.shift(6)) & (bid >= second.shift(6))
        for size in sizes:
            entry = walk(q, "asks", size).shift(-1)
            exit_price = walk(q, "bids", size).shift(-11)
            fees_factor = cost_factor(fees[venue], 0)
            pnl = (exit_price / entry * fees_factor - 1) * 10000
            for arm, mask in (
                ("signal", check & rebuilt),
                ("control", check & ~rebuilt),
            ):
                results.append(
                    dict(
                        venue=venue,
                        day=stamp,
                        unit="BTC",
                        size=size,
                        arm=arm,
                        eligible=int(mask.sum()),
                        missing_depth=int(pnl[mask].isna().sum()),
                        net=summary(pnl[mask]),
                    )
                )
    if not results:
        raise ValueError("No matching development depth/trade files")
    return {
        "scenarios": {
            "48": {
                "method": "Two previously quoted bid levels crossed, seller print confirmation; five-second recovery then one-second arrival, ten-second hold. Five-level VWAP. Overlapping events.",
                "fee_bps_per_side": fees,
                "results": results,
            }
        }
    }
