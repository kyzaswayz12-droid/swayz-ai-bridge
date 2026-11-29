"""BTC/USD paper decisions from finalized captures, priced on later minute marks."""

import json
from decimal import Decimal

from trading.depth_replay import POLICY, VENUES, sweep
from trading.live_paper_score import _ARCHIVE, market_inputs, trade_path

from .forward_ledger import decide, encode, resolve

MINUTE = 60
SECOND_US = 1000000
GRACE = 2 * 3600
DEFAULT_FEES = {
    "coinbase": 50.0,
    "kraken": 80.0,
}  # Frozen research assumptions, bps per side.


def rotation_clocks(db, captures, now, boundary):
    """Resume each retained finalized pair, including late arrivals and the previous segment's tail."""
    first = ((boundary + MINUTE + 59) // 60) * 60
    files = {venue: [] for venue in VENUES}
    for path in captures.glob("*.book.csv.gz"):
        match = _ARCHIVE.fullmatch(path.name)
        if match and trade_path(path).is_file():
            files[match[1]].append((int(match[2]), path.name))
    checkpoints = dict(db.execute("SELECT name,scanned_through FROM capture_progress"))
    clocks = set()
    for rotations in files.values():
        rotations.sort()
        for index, (stamp, name) in enumerate(rotations):
            opened = stamp // SECOND_US
            # The reader supports one-hour archives and five-minute rotations. A later
            # segment delimits an earlier one. Recheck the boundary of a newly seen file.
            end = opened + 3601
            if index + 1 < len(rotations):
                end = min(end, rotations[index + 1][0] // SECOND_US)
            stop = min(end, now) // MINUTE * MINUTE
            if stop < first or opened > now:
                continue
            previous = checkpoints.get(name)
            begin = max(first, opened // MINUTE * MINUTE)
            if previous is not None:
                begin = max(begin, previous + MINUTE)
            if begin > stop:
                continue
            clocks.update(range(begin, stop + 1, MINUTE))
            db.execute(
                "INSERT OR REPLACE INTO capture_progress VALUES (?,?)", (name, stop)
            )
    return clocks


def collect_marks(db, captures, now, boundary):
    clocks = rotation_clocks(db, captures, now, boundary)
    for r in db.execute(
        """SELECT entry,due FROM decisions d WHERE entry<=?
                         AND json_extract(plan,'$.source')='capture'
                         AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.seq=d.seq)""",
        (now,),
    ):
        clocks.update(t for t in r if boundary < t <= now)
    if not clocks:
        return
    complete = {
        r[0]
        for r in db.execute(
            "SELECT at FROM marks WHERE at BETWEEN ? AND ? GROUP BY at HAVING count(*)=2",
            (min(clocks), max(clocks)),
        )
    }
    probes = sorted(t * SECOND_US - 1 for t in clocks - complete)
    if not probes:
        return
    # Include the preceding segment when the first needed volume minute crosses a rotation.
    books, volumes = market_inputs(
        captures, [probes[0] - MINUTE * SECOND_US, *probes], probes, depth=10
    )
    for probe in probes:
        for venue in VENUES:
            book = books[venue].get(probe)
            volume = volumes.get((venue, probe))
            at = (probe + 1) // SECOND_US
            reason = None
            if book is None:
                reason = "missing_book"
            elif not 0 <= probe - book.received_us <= POLICY.max_quote_age_us:
                reason = "stale_book"
            elif book.bids[0][0] >= book.asks[0][0]:
                reason = "locked_or_crossed"
            elif volume is None:
                reason = "missing_trade_coverage"
            if reason:
                db.execute(
                    "INSERT OR REPLACE INTO unavailable VALUES (?,?,?)",
                    (at, venue, reason),
                )
                continue
            db.execute("DELETE FROM unavailable WHERE at=? AND venue=?", (at, venue))
            levels = {
                side: [[str(p), str(q)] for p, q in getattr(book, side)]
                for side in ("asks", "bids")
            }
            db.execute(
                "INSERT OR IGNORE INTO marks VALUES (?,?,?,?)",
                ((probe + 1) // SECOND_US, venue, encode(levels), float(volume)),
            )


def walk(book, side, size):
    levels = [(Decimal(p), Decimal(q)) for p, q in book[side]]
    requested = Decimal(str(size))
    filled, value, _ = sweep(levels, requested)
    if filled < requested:
        return None
    return float(value / filled)


def mid(book):
    return (float(book["asks"][0][0]) + float(book["bids"][0][0])) / 2


def observations(db, now, sizes, fees):
    last = db.execute(
        "SELECT max(at) FROM (SELECT at FROM marks GROUP BY at HAVING count(*)=2)"
    ).fetchone()[0]
    if last is None or not 0 <= now - last <= 600:
        return "awaiting_fresh_BTC_books_and_prints"
    rows = db.execute(
        "SELECT * FROM marks WHERE at BETWEEN ? AND ? ORDER BY at", (last - 3600, last)
    )
    history = {v: {} for v in VENUES}
    for row in rows:
        history[row["venue"]][row["at"]] = (json.loads(row["book"]), row["volume"])
    books = {v: history[v][last][0] for v in VENUES}
    features = {}
    for v, b in books.items():
        features[v + "_spread_bps"] = (
            10000 * (float(b["asks"][0][0]) - float(b["bids"][0][0])) / mid(b)
        )
        features[v + "_volume"] = history[v][last][1]
    features["venue_gap_bps"] = 10000 * (
        mid(books["kraken"]) / mid(books["coinbase"]) - 1
    )
    for size in sizes:
        observe_size(db, now, last, size, fees, books, history, features)
    return "BTC_observed"


def observe_size(db, now, last, size, fees, books, history, features):
    entry = (now // 60 + 2) * 60
    # One immutable scope per size, fee pair, and policy revision.
    scope = [
        "BTC/USD",
        "BTC",
        "USD",
        size,
        fees["coinbase"],
        fees["kraken"],
        "forward-v1",
    ]
    plan = {"source": "capture", "known_at": last, "quantity": size, "fees": fees}

    def save(sid, event, hold, policy, control, attributes=features):
        decide(
            db,
            sid=sid,
            scope=scope,
            event=event,
            now=now,
            entry=entry,
            due=entry + hold,
            features=attributes,
            plan=dict(
                plan,
                policy=policy,
                comparator=control,
                actions={
                    k: "sit_out" if v == "cash" else "enter"
                    for k, v in (("policy", policy), ("comparator", control))
                },
            ),
        )

    ask = {v: walk(b, "asks", size) for v, b in books.items()}
    # BTC starter. Price a long and cash at every observation, including paper sit-outs.
    save(0, str(last), 3600, "coinbase", "cash")
    if all(p is not None for p in ask.values()):
        cheap = min(ask, key=lambda v: ask[v] * (1 + fees[v] / 10000))
        # One-sided routing cost against the decision-time primary midpoint.
        save(
            59,
            str(last),
            60,
            cheap,
            "coinbase",
            dict(
                features,
                size_cost_gap_bps=10000 * (ask["kraken"] / ask["coinbase"] - 1),
            ),
        )
    ranges = {}
    for v in VENUES:
        if all(t in history[v] for t in range(last - 300, last, 60)):
            ranges[v] = max(mid(history[v][t][0]) for t in range(last - 300, last, 60))
    if len(ranges) == 2 and mid(books["coinbase"]) > ranges["coinbase"]:
        dual = mid(books["kraken"]) > ranges["kraken"]
        # Confirmation filter versus taking every primary break at the same size.
        save(
            51,
            str(last),
            3600,
            "coinbase" if dual else "cash",
            "coinbase",
            dict(features, confirmed=float(dual)),
        )


def cross_observations(db, now, sizes, fees):
    """Evaluate the external close against the two matching Coinbase marks."""
    entry = (now // MINUTE + 2) * MINUTE
    for sid, topic in ((61, "QQQ.hourly"), (66, "ETH-USD.hourly")):
        bar = db.execute(
            "SELECT * FROM bars WHERE topic=? AND at BETWEEN ? AND ? ORDER BY at DESC LIMIT 1",
            (topic, now - 900, now),
        ).fetchone()
        if bar is None:
            continue
        closed = bar["at"]
        books = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT book FROM marks WHERE venue='coinbase' AND at IN (?,?) ORDER BY at",
                (closed - 3600, closed),
            )
        ]
        if len(books) != 2:
            continue
        btc_move = mid(books[1]) / mid(books[0]) - 1
        if abs(btc_move) >= 0.001:
            continue
        bar_data = json.loads(bar["data"])
        move = bar_data["close"] / bar_data["open"] - 1
        if sid == 61:
            trigger = move > 0.003
        else:
            prior = db.execute(
                "SELECT at,data FROM bars WHERE topic=? AND at>=? AND at<? ORDER BY at",
                (topic, closed - 6 * 3600, closed),
            ).fetchall()
            if [r["at"] for r in prior] != list(range(closed - 6 * 3600, closed, 3600)):
                continue
            trigger = bar_data["close"] > max(
                json.loads(r["data"])["high"] for r in prior
            )
        if trigger or sid == 66 or abs(move) < 0.001:
            for size in sizes:
                decide(
                    db,
                    sid=sid,
                    scope=["cross-BTC/USD-v2", "coinbase", size, fees["coinbase"]],
                    event=str(closed),
                    now=now,
                    entry=entry,
                    due=entry + 3600,
                    features={
                        "external_move": move,
                        "btc_move": btc_move,
                        "trigger": float(trigger),
                    },
                    plan={
                        "source": "capture",
                        "known_at": max(closed, bar["received"]),
                        "quantity": size,
                        "fees": fees,
                        "policy": "coinbase",
                        "comparator": "cash",
                        "actions": {"policy": "enter", "comparator": "sit_out"},
                    },
                )


def payoff(v, decision, marks, plan, *, exit_at=None):
    q, fees = plan["quantity"], plan["fees"]
    if v == "cash":
        return 0.0
    if plan.get("position_at_decision") == "long":
        early = walk(marks[v, decision["entry"]], "bids", q)
        late = walk(marks[v, decision["due"]], "bids", q)
        if early is None or late is None:
            return None
        return 10000 * (late / early - 1)
    ask = walk(marks[v, decision["entry"]], "asks", q)
    if ask is None:
        return None
    paid = ask * (1 + fees[v] / 10000)
    if decision["sid"] == 59:
        ref = mid(marks["coinbase", plan["known_at"]])
        return 10000 * (1 - paid / ref)
    bid = walk(marks[v, exit_at or decision["due"]], "bids", q)
    if bid is None:
        return None
    return 10000 * (bid * (1 - fees[v] / 10000) / paid - 1)


def settle(db, now):
    rows = db.execute(
        """SELECT * FROM decisions d WHERE due<=? AND json_extract(plan,'$.source')='capture'
                       AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.seq=d.seq) ORDER BY due""",
        (now,),
    ).fetchall()
    for r in rows:
        plan = json.loads(r["plan"])
        clocks = {r["entry"]} if r["sid"] == 59 else {r["entry"], r["due"]}
        if r["sid"] == 59:
            clocks.add(plan["known_at"])
        if "target_price" in plan or "possible_leader" in plan:
            clocks.update(range(r["entry"], r["due"], MINUTE))
        marks = {
            (m["venue"], m["at"]): json.loads(m["book"])
            for t in clocks
            for m in db.execute("SELECT * FROM marks WHERE at=?", (t,))
        }
        venues = {plan["policy"], plan["comparator"]} - {"cash"}
        if r["sid"] == 59:
            required = {(v, r["entry"]) for v in venues} | {
                ("coinbase", plan["known_at"])
            }
        else:
            if "possible_leader" in plan:
                venues = set(VENUES)
            required = {(v, t) for v in venues for t in clocks}
        if not required.issubset(marks):
            if now >= r["due"] + GRACE:
                resolve(
                    db,
                    r,
                    now,
                    "incomplete",
                    {"reason": "missing_entry_or_exit_book_or_print_coverage"},
                )
            continue

        exit_at = r["due"]
        detail = {
            "entry_market_at": r["entry"],
            "exit_market_at": None if r["sid"] == 59 else exit_at,
        }
        if "target_price" in plan:
            # First monitored minute whose executable bid meets the precommitted target.
            for t in range(r["entry"] + MINUTE, r["due"], MINUTE):
                bid = walk(marks[plan["venue"], t], "bids", plan["quantity"])
                if bid is not None and bid >= plan["target_price"]:
                    exit_at = t
                    break
            detail["policy_exit_at"] = exit_at
        if "possible_leader" in plan:
            detail["first_to_move_2bps"] = "neither"
            for t in range(r["entry"] + MINUTE, r["due"] + MINUTE, MINUTE):
                moved = [
                    v
                    for v in VENUES
                    if abs(mid(marks[v, t]) / mid(marks[v, r["entry"]]) - 1) >= 0.0002
                ]
                if moved:
                    detail["first_to_move_2bps"] = (
                        moved[0] if len(moved) == 1 else "same_minute"
                    )
                    break
        policy = payoff(plan["policy"], r, marks, plan, exit_at=exit_at)
        control = payoff(plan["comparator"], r, marks, plan)
        if policy is None or control is None:
            resolve(db, r, now, "incomplete", {"reason": "insufficient_visible_depth"})
        else:
            resolve(
                db,
                r,
                now,
                "complete",
                dict(
                    detail,
                    gross_policy=payoff(
                        plan["policy"],
                        r,
                        marks,
                        dict(plan, fees=dict.fromkeys(VENUES, 0)),
                        exit_at=exit_at,
                    ),
                    gross_control=payoff(
                        plan["comparator"],
                        r,
                        marks,
                        dict(plan, fees=dict.fromkeys(VENUES, 0)),
                    ),
                ),
                policy,
                control,
            )
