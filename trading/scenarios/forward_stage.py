"""First-stage BTC paper screens on covered minutes. All decisions precede their entry."""

import json
from datetime import datetime, timedelta
from statistics import median

from .forward_btc import mid, walk
from .forward_ledger import decide
from .session_calendar import NY, PUBLICATION, session

STAGE = frozenset({22, 23, 24, 26, 29, 30, *range(41, 51), *range(52, 57), 58, 60})
# Preserve existing capture and external-bar adapters. Only the *new* inbox groups are staged.
DEFERRED = frozenset({*range(62, 66), *range(67, 71), *range(71, 101)})
VENUES = ("coinbase", "kraken")


def record(
    db,
    sid,
    venue,
    at,
    now,
    size,
    fees,
    arm,
    features,
    *,
    due=None,
    extra=None,
    clocks=None
):
    entry = (now // 60 + 2) * 60
    due = due or entry + 600
    if sid == 30:
        entry = min(extra["actual_open"], extra["fixed_london"])
    if due <= entry or entry <= now:
        return
    clocks = dict(clocks or {}, book_and_print_close=at)
    if max(clocks.values()) > now:
        raise ValueError("Input was unavailable at decision time")
    exiting = sid in (45, 52)
    plan = dict(
        source="stage",
        venue=venue,
        quantity=size,
        fees=fees,
        known_at=max(clocks.values()),
        input_clocks=clocks,
        arm="signal" if arm else "control",
        actions={
            "policy": "exit" if exiting else "enter",
            "comparator": "hold" if exiting else "sit_out",
        },
    )
    if sid in (47, 49, 50, 53, 55, 58, 60):
        plan["actions"] = {"policy": "policy", "comparator": "comparator"}
    if sid == 30:
        plan["actions"] = {
            "policy": "actual_us_open",
            "comparator": "fixed_london_open",
        }
    plan.update(extra or {})
    decide(
        db,
        sid=sid,
        scope=["stage-minute-v1", venue, size, fees["coinbase"], fees["kraken"]],
        event=str(entry if sid == 30 else at),
        now=now,
        entry=entry,
        due=due,
        features=features,
        plan=plan,
    )


def history(db, venue, end, length):
    rows = db.execute(
        """SELECT m.at,m.book,m.volume,s.buy,s.sell,s.buy_high,s.sell_low,s.largest_buy,s.buy_high_qty,s.sell_low_qty
        FROM marks m LEFT JOIN signed_flow s USING(venue,at)
        WHERE m.venue=? AND m.at BETWEEN ? AND ? ORDER BY m.at""",
        (venue, end - (length - 1) * 60, end),
    ).fetchall()
    if len(rows) != length:
        return []
    return [{**dict(r), "book": json.loads(r["book"])} for r in rows]


def depth(book, side):
    return sum(float(q) for _, q in book[side][:5])


def spread(b):
    return 10000 * (float(b["asks"][0][0]) - float(b["bids"][0][0])) / mid(b)


def local_rules(rows):
    books = [r["book"] for r in rows]
    px = [mid(b) for b in books]
    spreads = [spread(b) for b in books]
    baseline = median(spreads[:-1])
    if baseline > 0:
        yield 47, spreads[-1] > 2 * baseline, {
            "spread_bps": spreads[-1],
            "normal_bps": baseline,
        }, {"normal_bps": baseline, "direction": 1 if px[-1] >= px[-2] else -1}
    if any(r["buy"] is None for r in rows):
        return
    shares = [r["buy"] / (r["buy"] + r["sell"]) for r in rows]
    r = rows[-1]
    bids, asks = ([depth(b, s) for b in books] for s in ("bids", "asks"))
    imbalance = [b / (b + a) for b, a in zip(bids, asks)]
    attrs = {
        "buy_share": shares[-1],
        "bid_share": imbalance[-1],
        "spread_bps": spreads[-1],
    }
    yield 41, min(imbalance[-3:]) > 0.60 and shares[-1] > 0.60, attrs, {}
    if min(shares[-2:]) > 0.60:
        highs = [x["buy_high"] for x in rows[-3:]]
        lifted = all(highs) and highs[0] < highs[1] < highs[2]
        yield 42, bool(lifted), attrs, {}
    if shares[-2] < 0.35:
        yield 44, bids[-2] >= bids[-3] and px[-2] >= px[-3] * 0.9998 and px[-1] > px[
            -2
        ] and shares[-1] > 0.5, attrs, {}
    if shares[-2] > 0.65:
        yield 45, asks[-2] >= asks[-3] and px[-1] <= px[-3], attrs, {}
    typical = median(x["largest_buy"] for x in rows[:-2])
    if typical > 0 and rows[-2]["largest_buy"] >= 3 * typical and px[-2] > px[-3]:
        yield 46, px[-1] >= px[-2], attrs, {}
    # A minute-resolution sweep proxy requires a sale at/below the previous second bid,
    # a lower bid and material sell volume; it cannot identify a specific resting order.
    prev_bids = books[-3]["bids"]
    sold = rows[-2]["sell_low"]
    if (
        len(prev_bids) >= 2
        and sold
        and sold <= float(prev_bids[1][0])
        and float(books[-2]["bids"][0][0]) < float(prev_bids[1][0])
        and rows[-2]["sell"] >= sum(float(q) for _, q in prev_bids[:2])
    ):
        yield 48, bids[-1] >= 0.9 * bids[-3], attrs, {}
    for sid in (49, 50):
        yield sid, spreads[-1] > baseline, attrs, {}


def paired_rules(histories):
    for venue, peer in (("coinbase", "kraken"), ("kraken", "coinbase")):
        rows, other = histories[venue], histories[peer]
        p, q = ([mid(r["book"]) for r in history_] for history_ in (rows, other))
        gaps = [10000 * (b / a - 1) for a, b in zip(p, q)]
        features = {
            "peer_premium_bps": gaps[-1],
            "own_move_bps": 10000 * (p[-1] / p[-2] - 1),
            "peer_move_bps": 10000 * (q[-1] / q[-2] - 1),
        }
        if p[-1] > max(p[-6:-1]):
            yield 52, venue, q[-1] <= max(q[-6:-1]), features
        if q[-1] > q[-2] * 1.0002:
            yield 53, venue, p[-1] <= p[-2] * 1.0002, features
        if gaps[-1] > 0:
            yield 55, venue, min(gaps[-3:]) > max(1, median(gaps[:-3])), features
        if rows[-1]["buy"] is None or other[-1]["buy"] is None:
            continue
        own, foreign = rows[-1], other[-1]
        if (
            own["sell"] > own["buy"]
            and foreign["sell"] > foreign["buy"]
            and q[-1] < min(q[-6:-1])
        ):
            yield 56, venue, p[-1] >= min(p[-6:-1]), features
        if own["buy"] > own["sell"]:
            yield 58, venue, foreign["sell"] > foreign["buy"], features


def calendar_rules(db, now, at, sizes, fees):
    date = datetime.fromtimestamp(at, NY).date()
    hours = session(date)
    if not hours:
        return
    london, us, close, fixed = hours

    def mark(t):
        row = db.execute(
            "SELECT book FROM marks WHERE venue='coinbase' AND at=?", (t,)
        ).fetchone()
        return mid(json.loads(row[0])) if row else None

    def emit(sid, arm, features, until, clocks, extra=None):
        for size in sizes:
            record(
                db,
                sid,
                "coinbase",
                at,
                now,
                size,
                fees,
                arm,
                features,
                due=until,
                extra=extra,
                clocks={"session_calendar": PUBLICATION, **clocks},
            )

    # Minute marks handle New York's half-hour open and the UK/US DST mismatch.
    if at == us + 1800 and now < at + 600:
        a, b, c = mark(london), mark(us), mark(at)
        if a and b and c:
            data = {
                "london_bps": 10000 * (b / a - 1),
                "opening_bps": 10000 * (c / b - 1),
            }
            clocks = {"london_open": london, "us_open": us, "us_half_hour": at}
            if b > a:
                emit(22, c > b, data, at + 3600, clocks)
            if b < a:
                emit(23, c > a, data, at + 3600, clocks)
            emit(24, c > b, data, at + 3600, clocks)
    if at == close - 3600 and now < at + 600:
        p0, p1 = mark(at - 3600), mark(at)
        index = db.execute(
            "SELECT received,data FROM bars WHERE topic='equity_index.hourly' AND at=? AND received<=?",
            (at, now),
        ).fetchone()
        if index and p0 and p1 and p1 > p0:
            bar = json.loads(index["data"])
            emit(
                26,
                bar["close"] > bar["open"],
                {"index_move": bar["close"] / bar["open"] - 1, "btc_move": p1 / p0 - 1},
                close,
                {"index_available": index["received"], "btc_start": at - 3600},
            )
        past = history(db, "coinbase", at, 30)
        if past and all(r["buy"] is not None for r in past):
            buy = sum(r["buy"] for r in past)
            sell = sum(r["sell"] for r in past)
            if buy > sell:
                nxt = date + timedelta(days=1)
                while nxt.year in (2026, 2027, 2028) and session(nxt) is None:
                    nxt += timedelta(days=1)
                if nxt.year in (2026, 2027, 2028):
                    emit(
                        29,
                        nxt.month != date.month,
                        {"buy_share": buy / (buy + sell)},
                        close,
                        {"flow_start": at - 1800},
                    )
    # Record before *either* window, using activity as its registered target.
    if 0 < min(us, fixed) - now <= 300:
        emit(
            30,
            us != fixed,
            {"open_offset_minutes": (us - fixed) / 60},
            max(us, fixed) + 1800,
            {},
            {"actual_open": us, "fixed_london": fixed},
        )


def observe(db, now, sizes, fees):
    times = dict(
        db.execute("SELECT venue,max(at) FROM marks WHERE at<=? GROUP BY venue", (now,))
    )
    if "coinbase" in times and now - times["coinbase"] <= 600:
        # Calendar anchors need not coincide with a finalized archive boundary.
        for (at,) in db.execute(
            "SELECT at FROM marks WHERE venue='coinbase' AND at BETWEEN ? AND ? ORDER BY at",
            (now - 600, now),
        ):
            if at % 1800 == 0:
                calendar_rules(db, now, at, sizes, fees)
        if times["coinbase"] % 1800:
            calendar_rules(db, now, times["coinbase"], sizes, fees)
    histories = {}
    for venue, at in times.items():
        if now - at > 600:
            continue
        rows = history(db, venue, at, 16)
        if rows:
            for sid, arm, features, extra in local_rules(rows):
                for size in sizes:
                    record(
                        db, sid, venue, at, now, size, fees, arm, features, extra=extra
                    )
        histories[venue] = rows
    if set(histories) != set(VENUES):
        return
    at = min(times.values())
    pair = {v: history(db, v, at, 16) for v in VENUES}
    if not all(pair.values()):
        return
    for sid, venue, arm, features in paired_rules(pair):
        for size in sizes:
            record(db, sid, venue, at, now, size, fees, arm, features)
    for size in sizes:
        prices = [walk(pair[v][-1]["book"], "asks", size) for v in VENUES]
        if all(prices):
            half = [
                walk(pair[v][-1]["book"], "asks", size / 2) * (1 + fees[v] / 10000)
                for v in VENUES
            ]
            best = min(p * (1 + fees[v] / 10000) for p, v in zip(prices, VENUES))
            record(
                db,
                60,
                "coinbase",
                at,
                now,
                size,
                fees,
                sum(half) / 2 < best,
                {"cost_gap": 10000 * (prices[1] / prices[0] - 1)},
            )


def price_study(db, row, plan, failures=None):
    """Return gross and costed policy/comparator bps on the same initial capital."""
    sid, start, end = row["sid"], row["entry"], row["due"]
    v, q = plan["venue"], plan["quantity"]
    peer = "kraken" if v == "coinbase" else "coinbase"
    def missing(venue, at, field):
        if failures is not None:
            cause = db.execute("SELECT reason FROM unavailable WHERE venue=? AND at=?", (venue, at)).fetchone()
            item = dict(venue=venue, at=at, input=field, cause=cause[0] if cause else "unrecorded")
            if item not in failures:
                failures.append(item)

    if sid == 30:

        def volume(opened):
            count, total = db.execute(
                "SELECT count(*),sum(volume) FROM marks WHERE venue=? AND at>? AND at<=?",
                (v, opened, opened + 1800),
            ).fetchone()
            if count != 30 and failures is not None:
                present = {r[0] for r in db.execute("SELECT at FROM marks WHERE venue=? AND at>? AND at<=?",
                                                     (v, opened, opened+1800))}
                for at in range(opened+60, opened+1801, 60):
                    if at not in present:
                        missing(v, at, "volume")
            return total if count == 30 else None

        a, b = volume(plan["actual_open"]), volume(plan["fixed_london"])
        if a is not None and b is not None:
            return {
                "metric": "BTC volume in opening half hour",
                "actual_volume_btc": a,
                "fixed_volume_btc": b,
            }
        return None
    both = sid in (55, 58, 60)
    venues = (v, peer) if both else (v,)
    books = {
        venue: {
            r["at"]: json.loads(r["book"])
            for r in db.execute(
                "SELECT at,book FROM marks WHERE venue=? AND at BETWEEN ? AND ?",
                (venue, start, end),
            )
        }
        for venue in venues
    }
    absent = [(venue, at) for venue in venues for at in (start, end) if at not in books[venue]]
    if absent:
        for venue, at in absent:
            missing(venue, at, "book")
        return None

    def ret(ask, bid, fee):
        if not ask or not bid:
            return None
        return (
            10000 * (bid / ask - 1),
            10000 * ((bid * (1 - fee)) / (ask * (1 + fee)) - 1),
        )

    def price(venue, at, side, size):
        px = walk(books[venue][at], side, size)
        if px is None and failures is not None:
            item = dict(venue=venue, at=at, input=side, quantity=size, cause="insufficient_visible_depth")
            if item not in failures:
                failures.append(item)
        return px

    def long(venue, arrival):
        return ret(price(venue, arrival, "asks", q), price(venue, end, "bids", q), plan["fees"][venue]/10000)

    fee = plan["fees"][v] / 10000
    policy, control = None, (0.0, 0.0)
    if sid not in (45, 50, 52, 60):
        policy = long(v, start)
    if sid in (45, 52):
        early = price(v, start, "bids", q)
        late = price(v, end, "bids", q)
        if not early or not late:
            return None
        ref = mid(books[v][start])
        policy, control = (
            (10000 * (px / ref - 1), 10000 * (px * (1 - fee) / ref - 1))
            for px in (early, late)
        )
    if sid in (47, 53, 58):
        control = policy
        if sid == 53:
            if start + 60 not in books[v]:
                missing(v, start + 60, "book")
                return None
            control = long(v, start + 60)
        else:
            policy = (0.0, 0.0)
            for t in range(start, end - 60, 60):
                if t not in books[v] or t + 60 not in books[v]:
                    for at in (t, t+60):
                        if at not in books[v]:
                            missing(v, at, "book")
                    return None
                if sid == 47:
                    trigger = (
                        spread(books[v][t]) <= plan["normal_bps"]
                        and (mid(books[v][t]) - mid(books[v][start]))
                        * plan["direction"]
                        >= 0
                    )
                else:
                    flows = [
                        db.execute(
                            "SELECT buy,sell FROM signed_flow WHERE at=? AND venue=?",
                            (t, venue),
                        ).fetchone()
                        for venue in venues
                    ]
                    if not all(flows):
                        for venue, flow in zip(venues, flows):
                            if flow is None:
                                missing(venue, t, "signed_flow")
                        return None
                    trigger = all(r["buy"] > r["sell"] for r in flows)
                if trigger:
                    policy = long(v, t + 60)
                    break
    if sid == 55:
        control = long(peer, start)
    if sid in (49, 50):
        bid, ask = (float(books[v][start][s][0][0]) for s in ("bids", "asks"))
        bought = sold = False
        for t in range(start + 60, end, 60):
            flow = db.execute(
                "SELECT * FROM signed_flow WHERE venue=? AND at=?", (v, t)
            ).fetchone()
            if flow is None:
                # A covered minute with zero trades cannot fill either quote.
                quiet = db.execute(
                    "SELECT volume FROM marks WHERE venue=? AND at=?", (v, t)
                ).fetchone()
                if quiet is not None and quiet[0] == 0:
                    continue
                missing(v, t, "signed_flow")
                return None
            bought |= bool(
                flow["sell_low"]
                and flow["sell_low"] < bid
                and flow["sell_low_qty"] >= q
            )
            sold |= bool(
                flow["buy_high"]
                and flow["buy_high"] > ask
                and flow["buy_high_qty"] >= q
            )
        if sid == 49:
            control = policy
        else:
            control = (0.0, 0.0)
        buy_leg = ret(bid, price(v, end, "bids", q), fee) if bought else (0.0, 0.0)
        if buy_leg is None:
            return None
        if sid == 49:
            policy = buy_leg
        else:
            # One funded bid plus one pre-owned unit, normalized to that total capital.
            # Benchmark rests the bid only. Both start with the same funded inventory.
            cover = price(v, end, "asks", q) if sold else bid
            if not cover:
                return None
            sell_leg = (
                (
                    10000 * (ask - cover) / bid,
                    10000 * (ask * (1 - fee) - cover * (1 + fee)) / bid,
                )
                if sold
                else (0.0, 0.0)
            )
            if bought and sold:
                policy = (
                    5000 * (ask - bid) / bid,
                    5000 * (ask * (1 - fee) - bid * (1 + fee)) / bid,
                )
            else:
                policy = tuple((a + b) / 2 for a, b in zip(buy_leg, sell_leg))
            control = tuple(x / 2 for x in buy_leg)
    if sid == 60:
        halves = [price(x, start, "asks", q / 2) for x in venues]
        singles = [
            (price(x, start, "asks", q), plan["fees"][x] / 10000) for x in venues
        ]
        singles = [(px, f) for px, f in singles if px is not None]
        if not all(halves) or not singles:
            return None
        ref = mid(books[v][start])

        def cost(px):
            return 10000 * (1 - px / ref)

        policy = (
            cost(sum(halves) / 2),
            cost(
                sum(p * (1 + plan["fees"][x] / 10000) for p, x in zip(halves, venues))
                / 2
            ),
        )
        best, f = min(singles, key=lambda z: z[0] * (1 + z[1]))
        control = (cost(best), cost(best * (1 + f)))
    if policy is None or control is None:
        return None
    return {
        "gross_policy": policy[0],
        "gross_control": control[0],
        "policy": policy[1],
        "control": control[1],
    }


def settle(db, now):
    from .forward_ledger import resolve

    rows = db.execute(
        """SELECT d.* FROM decisions d LEFT JOIN outcomes o USING(seq)
        WHERE o.seq IS NULL AND d.due<=? AND json_extract(plan,'$.source')='stage'""",
        (now,),
    ).fetchall()
    for row in rows:
        failures = [] if now >= row["due"] + 7200 else None
        result = price_study(db, row, json.loads(row["plan"]), failures)
        if result is None:
            if now >= row["due"] + 7200:
                resolve(
                    db,
                    row,
                    now,
                    "incomplete",
                    {"reason": "missing_covered_books_signed_flow_or_depth", "inputs": failures},
                )
        elif row["sid"] == 30:
            resolve(db, row, now, "activity", result)
        else:
            resolve(
                db, row, now, "complete", result, result["policy"], result["control"]
            )
