"""Paper execution screens on receipt-timed top-of-book and trade archives."""

from collections import defaultdict
from datetime import date

import numpy as np
import pandas as pd

from trading.pretraining import FINAL_TEST_FROM


SECOND = 1_000_000


def seconds(path, day, venue, quotes):
    start = int(pd.Timestamp(day, tz="UTC").timestamp())
    fields = ["exchange", "symbol", "local_timestamp"]
    fields += (
        ["bid_price", "ask_price", "bid_amount", "ask_amount"]
        if quotes
        else ["price", "side", "amount"]
    )
    pieces = []
    profiles = []
    last = 0
    for frame in pd.read_csv(path, chunksize=400_000, usecols=fields):
        ts = frame.local_timestamp
        if (
            not ts.is_monotonic_increasing
            or ts.iloc[0] < last
            or not frame.exchange.eq(venue).all()
            or not frame.symbol.isin(["BTC-USD", "XBT/USD"]).all()
        ):
            raise ValueError(f"Unordered or mismatched data in {path}")
        last = ts.iloc[-1]
        # A receipt in [t-1, t) is available at the boundary t.
        frame["second"] = ts // SECOND + 1
        frame = frame[(frame.second > start) & (frame.second < start + 86400)].copy()
        if quotes:
            pieces.append(
                frame.groupby("second").last()[["local_timestamp", *fields[3:]]]
            )
        else:
            if not frame.side.isin(["buy", "sell"]).all():
                raise ValueError("Unknown aggressor side")
            frame["buy"] = frame.amount.where(frame.side == "buy", 0)
            frame["sell"] = frame.amount.where(frame.side == "sell", 0)
            frame["value"] = frame.price * frame.amount
            frame["prints"] = 1
            frame["sell_min"] = frame.price.where(frame.side == "sell")
            frame["buy_max"] = frame.price.where(frame.side == "buy")
            pieces.append(
                frame.groupby("second").agg(
                    {
                        "buy": "sum",
                        "sell": "sum",
                        "value": "sum",
                        "prints": "sum",
                        "sell_min": "min",
                        "buy_max": "max",
                    }
                )
            )
            band = np.floor(np.log(frame.price) / np.log1p(0.001)).astype(int)
            minute = (frame.second - 1) // 60
            profiles.append(
                frame.groupby(
                    [minute.rename("minute"), band.rename("band")]
                ).amount.sum()
            )
    if not pieces:
        raise ValueError(f"Empty source {path}")
    grouped = pd.concat(pieces).groupby(level=0)
    index = pd.RangeIndex(start, start + 86400)
    if quotes:
        q = grouped.last().reindex(index).ffill(limit=2)
        fresh = q.index * SECOND - q.local_timestamp <= 2 * SECOND
        valid = (
            fresh
            & (q.ask_price > q.bid_price)
            & (q.bid_price > 0)
            & (q.bid_amount > 0)
            & (q.ask_amount > 0)
        )
        return q.where(valid)
    prints = grouped.agg(
        {
            "buy": "sum",
            "sell": "sum",
            "value": "sum",
            "prints": "sum",
            "sell_min": "min",
            "buy_max": "max",
        }
    ).reindex(index)
    first, last = prints.prints.first_valid_index(), prints.prints.last_valid_index()
    if first is not None:
        totals = ["buy", "sell", "value", "prints"]
        prints.loc[first:last, totals] = prints.loc[first:last, totals].fillna(0)
    histogram = (
        pd.concat(profiles)
        .groupby(level=["minute", "band"])
        .sum()
        .unstack(fill_value=0)
    )
    histogram = (
        histogram.reindex(range(start // 60, (start + 86400) // 60), fill_value=0)
        .rolling(15)
        .sum()
    )
    mode = histogram.fillna(0).idxmax(axis=1).where(histogram.sum(axis=1) > 0)
    prints["profile"] = pd.Series(
        (prints.index // 60 - 1).map(mode), index=prints.index
    )
    totals = prints.buy + prints.sell
    prints["vwap"] = prints.value.cumsum() / totals.cumsum().replace(0, np.nan)
    return prints


def venue_masks(q, p):
    mid = (q.ask_price + q.bid_price) / 2
    spread = (q.ask_price / q.bid_price - 1) * 10000
    buy, sell = p.buy.rolling(10).sum(), p.sell.rolling(10).sum()
    vol = buy + sell
    heavy = vol > vol.shift().rolling(600).quantile(0.85)
    buy_pressure = (buy > 2 * sell) & heavy
    sell_pressure = (sell > 2 * buy) & heavy
    change = mid / mid.shift(10) - 1
    imbalance = (q.bid_amount / (q.bid_amount + q.ask_amount)).rolling(5).mean()
    upsteps = (q.ask_price.diff() > 0).rolling(10).sum()
    up = mid > mid.shift()
    down = mid < mid.shift()
    buysize = p.buy.shift(2) > p.buy.shift(3).rolling(600).quantile(0.99)
    tight = spread < spread.shift().rolling(600).median() * 1.25
    shock = spread.shift(5) > spread.shift(6).rolling(600).quantile(0.95)
    prior = mid.shift().rolling(60).max()
    broken = mid > prior
    crossed = (mid.shift() <= prior.shift()) & broken
    bid_refill = q.bid_amount > q.bid_amount.shift(2)
    ask_refill = q.ask_amount > q.ask_amount.shift(2)
    # Quote and print timestamps cannot identify individual order IDs.
    masks = {
        20: (
            (p.profile > p.profile.shift(900)) & (mid > (1.001**p.profile)) & up,
            (p.profile == p.profile.shift(900)) & (mid > (1.001**p.profile)) & up,
        ),
        37: (
            (mid.shift(6) <= p.vwap.shift(6)) & ((mid > p.vwap).rolling(5).sum() == 5),
            (mid.shift(6) <= p.vwap.shift(6))
            & (mid.shift(3) > p.vwap.shift(3))
            & (mid < p.vwap),
        ),
        38: (
            (mid < 1.001**p.profile) & (abs(mid / mid.shift(900) - 1) < 0.0005),
            (mid >= 1.001**p.profile) & (abs(mid / mid.shift(900) - 1) < 0.0005),
        ),
        17: (
            crossed & heavy & (p.prints.rolling(10).sum() >= 15),
            crossed & heavy & (p.prints.rolling(10).sum() < 15),
        ),
        41: (buy_pressure & (imbalance > 0.7), buy_pressure & (imbalance <= 0.7)),
        42: (buy_pressure & (upsteps >= 3), buy_pressure & (upsteps < 3)),
        44: (
            sell_pressure.shift(1) & (abs(change.shift()) < 0.0001) & bid_refill & up,
            sell_pressure.shift(1) & up & ~bid_refill,
        ),
        45: (
            buy_pressure.shift(1) & (abs(change.shift()) < 0.0001) & ask_refill & down,
            buy_pressure.shift(1) & down & ~ask_refill,
        ),
        46: (
            buysize & (mid >= mid.shift(2)) & (mid.shift(2) > mid.shift(3)),
            buysize & (mid < mid.shift(2)),
        ),
        47: (shock & tight & (change > 0), shock & ~tight & (change > 0)),
    }
    return mid, change, vol, buy_pressure, sell_pressure, masks


def micro_study(roots, sizes, fees, maker_fees):
    if (
        not sizes
        or len(set(sizes)) != len(sizes)
        or not all(np.isfinite(s) and s > 0 for s in sizes)
    ):
        raise ValueError("Supply unique positive quantities in instrument units")
    for schedule in (fees, maker_fees):
        if set(schedule) != {"coinbase", "kraken"} or not all(
            np.isfinite(f) and 0 <= f < 10000 for f in schedule.values()
        ):
            raise ValueError("Supply a valid per-side fee for each venue")
    files = {}
    for root in roots:
        for path in sorted((root / "quotes").glob("*.csv.gz")):
            venue, stamp = path.name.removesuffix(".csv.gz").split("-", 1)
            day = date.fromisoformat(stamp)
            if (
                venue in fees
                and day < FINAL_TEST_FROM
                and (root / "trades" / path.name).exists()
            ):
                files.setdefault(day, {})[venue] = (path, root / "trades" / path.name)
    observed = defaultdict(list)
    coverage = {}

    def record(key, eligible, values):
        rows = values.loc[eligible.fillna(False)]
        observed[key].append(
            (day.isoformat(), len(rows), rows.count(), rows.sum(), (rows > 0).sum())
        )

    days = [
        day for day, sources in sorted(files.items()) if sources.keys() == fees.keys()
    ]
    if not days:
        raise ValueError("No paired development days")
    for day in days:
        books, mids, changes, volume, buys, sells, tests, trade_data = (
            {},
            {},
            {},
            {},
            {},
            {},
            {},
            {},
        )
        for venue, (qp, tp) in files[day].items():
            q, prints = seconds(qp, day, venue, True), seconds(tp, day, venue, False)
            books[venue] = q
            trade_data[venue] = prints
            (
                mids[venue],
                changes[venue],
                volume[venue],
                buys[venue],
                sells[venue],
                tests[venue],
            ) = venue_masks(q, prints)
        coverage[day.isoformat()] = {
            v: int(q.ask_price.count()) for v, q in books.items()
        }
        for venue, peer in (("coinbase", "kraken"), ("kraken", "coinbase")):
            q, other = books[venue], books[peer]
            m, pm = mids[venue], mids[peer]
            u, pu = m > m.shift().rolling(60).max(), pm > pm.shift().rolling(60).max()
            single, dual = u & ~pu, u & pu
            lagged = (changes[peer] > 0.0002) & (abs(changes[venue]) < 0.00005)
            prem = m / pm - 1
            share = volume[peer] / (volume[peer] + volume[venue]).replace(0, np.nan)
            tests[venue].update(
                {
                    51: (dual, single),
                    52: (single, dual),
                    53: (
                        lagged,
                        (abs(changes[venue]) < 0.00005)
                        & (abs(changes[peer]) < 0.00005),
                    ),
                    55: (
                        (prem < -0.0002).rolling(10).sum() == 10,
                        (prem < -0.0002) & (prem.shift() >= -0.0002),
                    ),
                    56: (
                        sells[venue]
                        & sells[peer]
                        & (m > m.shift())
                        & (pm > pm.shift(10)),
                        sells[venue] & sells[peer] & (pm <= pm.shift(10)),
                    ),
                    57: (
                        (share > 0.8) & (changes[peer] > 0.0002),
                        (share.between(0.4, 0.6)) & (changes[peer] > 0.0002),
                    ),
                    58: (buys[venue] & buys[peer], buys[venue] & sells[peer]),
                }
            )
            # Probes 30 seconds apart; one second decision-to-arrival,
            # then ten seconds exposed. Stale or too-small best quotes stay missing.
            grid = pd.Series((q.index % 30 == 0), index=q.index)
            both = m.notna() & pm.notna()
            for size in sizes:
                ask = q.ask_price.shift(-1).where(q.ask_amount.shift(-1) >= size)
                bid = q.bid_price.shift(-11).where(q.bid_amount.shift(-11) >= size)
                fee = fees[venue] / 10000
                net = (bid * (1 - fee) / (ask * (1 + fee)) - 1) * 10000
                for sid, (treatment, control) in tests[venue].items():
                    for arm, mask in (("signal", treatment), ("control", control)):
                        outcome = net
                        if sid in (45, 52):
                            # Incremental value of selling now vs selling ten seconds later.
                            now = q.bid_price.shift(-1).where(
                                q.bid_amount.shift(-1) >= size
                            )
                            outcome = (now / bid - 1) * 10000
                        record((sid, venue, size, arm), grid & both & mask, outcome)
                # Immutable quotes chosen at decision. Only later trade-throughs count
                # in the base case. Equality is an optimistic sensitivity. Volume
                # ahead of the order and queue priority are unknown.
                prints = trade_data[venue]
                low = prints.sell_min.shift(-11).rolling(10, min_periods=1).min()
                high = prints.buy_max.shift(-11).rolling(10, min_periods=1).max()
                price_in, price_out = q.bid_price, q.ask_price
                bid_end = q.bid_price.shift(-12).where(q.bid_amount.shift(-12) >= size)
                ask_end = q.ask_price.shift(-12).where(q.ask_amount.shift(-12) >= size)
                aggr_buy = prints.buy.shift(-11).rolling(10).sum()
                aggr_sell = prints.sell.shift(-11).rolling(10).sum()
                mature = (
                    bid_end.notna()
                    & ask_end.notna()
                    & aggr_buy.notna()
                    & aggr_sell.notna()
                )
                for arm, bought, sold in (
                    ("trade_through", low < price_in, high > price_out),
                    ("touch_ceiling", low <= price_in, high >= price_out),
                ):
                    bought = bought & (aggr_sell >= size)
                    sold = sold & (aggr_buy >= size)
                    # Each probe starts with cash and sufficient BTC inventory for
                    # one ask; relative-to-initial-inventory marked P&L per one order.
                    passive_fee = maker_fees[venue] / 10000
                    one = (
                        bid_end * (1 - fee) / (price_in * (1 + passive_fee)) - 1
                    ).where(bought, 0.0)
                    cashflow = (price_out * (1 - passive_fee)).where(sold, 0.0) - (
                        price_in * (1 + passive_fee)
                    ).where(bought, 0.0)
                    balance = (
                        cashflow
                        + (bid_end * (1 - fee)).where(bought & ~sold, 0.0)
                        - (ask_end * (1 + fee)).where(sold & ~bought, 0.0)
                    )
                    record(
                        (49, venue, size, arm), grid & both, (one * 10000).where(mature)
                    )
                    record(
                        (50, venue, size, arm),
                        grid & both,
                        (balance / m * 10000).where(mature),
                    )
                record(
                    (49, venue, size, "immediate"),
                    grid & both,
                    ((bid_end * (1 - fee) / (ask * (1 + fee)) - 1) * 10000).where(
                        mature
                    ),
                )
                peer_fee = fees[peer] / 10000
                crossed = other.bid_price * (1 - peer_fee) > q.ask_price * (1 + fee)
                cross_bid = other.bid_price.shift(-1).where(
                    other.bid_amount.shift(-1) >= size
                )
                pair = (cross_bid * (1 - peer_fee) / (ask * (1 + fee)) - 1) * 10000
                record((54, venue, size, "signal"), grid & both & crossed, pair)
                record(
                    (54, venue, size, "control"),
                    grid & both & crossed,
                    pair.where(pair.isna(), 0.0),
                )
                if venue != "coinbase":
                    continue
                # Route using decision-time depth and price. Score on later quotes.
                pa = other.ask_price.shift(-1).where(other.ask_amount.shift(-1) >= size)
                cost_a, cost_b = (
                    q.ask_price * (1 + fee),
                    other.ask_price * (1 + peer_fee),
                )
                choose_b = (other.ask_amount >= size) & (
                    (cost_b < cost_a) | (q.ask_amount < size)
                )
                feasible = (q.ask_amount >= size) | (other.ask_amount >= size)
                best = (
                    (ask * (1 + fee))
                    .where(~choose_b, pa * (1 + peer_fee))
                    .where(feasible)
                )
                base = ask * (1 + fee)
                record(
                    (59, "paired", size, "signal"),
                    grid & both,
                    (base / best - 1) * 10000,
                )
                a_size = q.ask_amount.clip(upper=size).where(
                    cost_a <= cost_b, (size - other.ask_amount).clip(lower=0)
                )
                b_size = size - a_size
                fillable = ((a_size == 0) | (q.ask_amount.shift(-1) >= a_size)) & (
                    (b_size == 0) | (other.ask_amount.shift(-1) >= b_size)
                )
                split = (
                    (q.ask_price.shift(-1) * (1 + fee) * a_size).where(a_size > 0, 0)
                    + (other.ask_price.shift(-1) * (1 + peer_fee) * b_size).where(
                        b_size > 0, 0
                    )
                ) / size
                split = split.where(
                    fillable & (a_size <= q.ask_amount) & (b_size <= other.ask_amount)
                )
                record(
                    (60, "paired", size, "signal"),
                    grid & both,
                    (best / split - 1) * 10000,
                )
    result = []
    daily_groups = []
    for (sid, venue, size, arm), groups in sorted(observed.items()):
        for observed_day, count, valid_count, _, _ in groups:
            daily_groups.append(
                dict(
                    day=observed_day,
                    id=sid,
                    venue=venue,
                    size_units=size,
                    arm=arm,
                    eligible=int(count),
                    priced=int(valid_count),
                )
            )
        n, valid, total, wins = np.asarray([g[1:] for g in groups]).sum(axis=0)
        result.append(
            dict(
                id=sid,
                venue=venue,
                size_units=size,
                arm=arm,
                eligible=int(n),
                priced=int(valid),
                missing_or_insufficient=int(n - valid),
                mean_bps=round(total / valid, 4) if valid else None,
                positive_fraction=round(wins / valid, 4) if valid else None,
            )
        )
    return {
        "coverage_seconds": coverage,
        "sizes_units": sizes,
        "fee_bps_per_side": fees,
        "maker_fee_bps_per_side": maker_fees,
        "results": result,
        "daily_groups": daily_groups,
        "measurement": "54 conditional simultaneous top-of-book spread, 59/60 execution savings; 45/52 earlier-exit savings; others ten-second markouts after fees. Gross signals and routing are exploratory.",
    }
