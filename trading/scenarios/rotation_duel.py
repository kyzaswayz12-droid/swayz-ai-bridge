"""A forward-only, fee- and size-aware comparison on the expanded hourly quote feed."""
import json
import math
from hashlib import sha256
from pathlib import Path

from . import forward_rotation as rotation
from .forward_ledger import encode
from .monthly_screen import week

HOUR = rotation.HOUR
SPEC = dict(version=1, capital=1000., hours=8*7*24, max_decision_delay=1800,
            consecutive_tolerance=300, min_weeks=4, min_labels=30, uncertainty_multiplier=1.96,
            fees=rotation.EXPANDED_FEES, benchmark="existing all-market rotation",
            challenger="hold unless the costed lead survives weekly uncertainty and omission of any one week",
            primary="difference in final bid-marked equity after actual simulated fees",
            diagnostics=["fees", "peak-to-trough marked drawdown", "unmarked observations",
                         "one-hour gains missed and losses avoided by declining switches"],
            fill="next adjacent hourly observation at displayed bid or ask; all legs or none",
            terminal="last scheduled slot; inconclusive if absent, unmarked, no joint-market forecast or no scored disagreement")
# Freeze even execution semantics, including the shared quote and fee helpers.
SPEC_HASH = sha256(encode(SPEC).encode() + Path(__file__).read_bytes() +
                   Path(rotation.__file__).read_bytes()).hexdigest()


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rotation_duel_spec(
        id INTEGER PRIMARY KEY CHECK(id=1), armed INTEGER, hash TEXT, specification TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS rotation_duel(slot INTEGER PRIMARY KEY, report TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS rotation_duel_weeks(
        symbol TEXT, regime TEXT, week INTEGER, n INTEGER, total REAL,
        PRIMARY KEY(symbol,regime,week))""")
    db.execute("CREATE TABLE IF NOT EXISTS rotation_duel_cursor(id INTEGER PRIMARY KEY CHECK(id=1),slot INTEGER)")


def register(db, now):
    db.execute("INSERT OR IGNORE INTO rotation_duel_spec VALUES(1,?,?,?)", (now,SPEC_HASH,encode(SPEC)))
    return db.execute("SELECT armed,hash FROM rotation_duel_spec WHERE id=1").fetchone()


def adjacent(a, b):
    return b//HOUR == a//HOUR + 1 and abs(b-a-HOUR) <= SPEC["consecutive_tolerance"]


def update_weeks(db, src, slot):
    """Historical quotes may warm uncertainty; only adjacent returns mature at this slot."""
    cursor = db.execute("SELECT slot FROM rotation_duel_cursor WHERE id=1").fetchone()
    if cursor and cursor[0] >= slot:
        return
    start = cursor[0] if cursor else -1
    previous = None
    for _, raw in src.execute("SELECT slot,report FROM rotation WHERE slot BETWEEN ? AND ? ORDER BY slot",
                              (start,slot)):
        snap = json.loads(raw)
        if previous and adjacent(previous["observed_at"], snap["observed_at"]):
            for symbol, regime in previous["regime"].items():
                if symbol in snap["mid"] and symbol in previous["mid"]:
                    change = snap["mid"][symbol]/previous["mid"][symbol]-1
                    db.execute("""INSERT INTO rotation_duel_weeks VALUES(?,?,?,1,?)
                        ON CONFLICT(symbol,regime,week) DO UPDATE SET n=n+1,total=total+excluded.total""",
                        (symbol,regime,week(snap["observed_at"]),change))
        previous = snap
    db.execute("INSERT OR REPLACE INTO rotation_duel_cursor VALUES(1,?)", (slot,))


def bounds(db, symbol, snap):
    """Weekly cluster standard error and worst leave-one-week-out mean."""
    if symbol == "cash":
        return (0., 0.)
    rows = list(db.execute("""SELECT n,total FROM rotation_duel_weeks WHERE
        symbol=? AND regime=? AND week<?""",(symbol,snap["regime"][symbol],week(snap["observed_at"]))))
    k = len(rows)
    n = sum(count for count, _ in rows)
    if k < SPEC["min_weeks"] or n < SPEC["min_labels"]:
        return None
    total = sum(x for _, x in rows)
    mean = total/n
    error = math.sqrt(k/(k-1)*sum((x-count*mean)**2 for count,x in rows))/n
    margin = SPEC["uncertainty_multiplier"]*error
    omitted = [(total-x)/(n-count) for count,x in rows]
    return (min(mean-margin,min(omitted)), max(mean+margin,max(omitted)))


def choose(db, positions, snap, cautious):
    held, = positions
    forecasts, books = snap["forecast"], snap["books"]
    target, reason, edge = rotation.selection(positions,books,forecasts,rotation.EXPANDED_FEES,SPEC["fees"])
    decision = dict(held=held, proposed=target, target=target, reason=reason, estimated_edge=edge)
    if not cautious or target == held:
        return decision
    target_bounds, held_bounds = bounds(db,target,snap), bounds(db,held,snap)
    if target_bounds is None or held_bounds is None:
        decision.update(target=held,reason="insufficient_independent_weeks")
    else:
        cost = forecasts.get(target,0.) - forecasts.get(held,0.) - edge
        lower = target_bounds[0] - held_bounds[1] - cost
        decision["conservative_edge"] = lower
        if lower <= 0:
            decision.update(target=held,reason="uncertain_after_costs")
    return decision


def fill(positions, target, books):
    if target in positions:
        return positions, "hold", 0.
    fees = SPEC["fees"]
    after, status = rotation.rebalance(positions, {target:1.}, books, fees)
    paid = 0.
    if status == "filled":
        for sym, quantity in positions.items():
            if sym != "cash":
                paid += quantity*books[sym][0]*fees[sym]
        if target != "cash":
            paid += after[target]*books[target][1]*fees[target]
    return after, status, paid


def account(previous, db, snap, linked, cautious, decide):
    start = SPEC["capital"]
    positions = previous.get("positions", {"cash":start})
    choice = previous.get("decision")
    status = "no_prior_decision"
    paid = 0.
    if linked and choice:
        positions, status, paid = fill(positions,choice["target"],snap["books"])
    equity = rotation.value(positions,snap["books"])
    peak = previous.get("peak",start)
    drawdown = previous.get("max_drawdown_pct",0.)
    if equity is not None:
        peak = max(peak,equity)
        drawdown = max(drawdown,100*(1-equity/peak))
    return dict(positions=positions, fill=status, equity=equity, net=None if equity is None else equity-start,
                peak=peak,max_drawdown_pct=drawdown,fees=previous.get("fees",0.)+paid,
                unmarked=previous.get("unmarked",0)+int(equity is None),
                fills=previous.get("fills",0)+int(status=="filled"),
                decision=choose(db,positions,snap,cautious) if decide else None)


def attribution(prev, snap, linked, allow_followup):
    stats = dict(prev.get("skips", dict(missed_winners=0,avoided_losses=0,ties=0,unpriced=0)))
    pending = prev.get("counterfactual")
    if pending:
        followed = rotation.value(pending["follow"],snap["books"]) if linked else None
        held = rotation.value(pending["hold"],snap["books"]) if linked else None
        if followed is None or held is None:
            stats["unpriced"] += 1
        else:
            delta = followed-held
            category = "missed_winners" if delta>1e-8 else "avoided_losses" if delta < -1e-8 else "ties"
            stats[category] += 1
    previous = prev.get("cautious",{})
    decision = previous.get("decision")
    next_pending = None
    if decision and decision["target"] != decision["proposed"]:
        before = previous["positions"]
        if linked and allow_followup:
            after, status, _ = fill(before,decision["proposed"],snap["books"])
            if status == "filled":
                next_pending = dict(hold=before,follow=after)
        if next_pending is None:
            stats["unpriced"] += 1
    return stats,next_pending


def observe(db, src, now):
    armed, fingerprint = register(db, now)
    if fingerprint != SPEC_HASH:
        return dict(state="frozen specification changed", armed=armed)
    last = db.execute("SELECT slot,report FROM rotation_duel ORDER BY slot DESC LIMIT 1").fetchone()
    prior = json.loads(last[1]) if last else {}
    end_slot = armed//HOUR + SPEC["hours"]
    row = src.execute("SELECT slot,report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()
    state = dict(armed=armed, hash=fingerprint, end_slot=end_slot)
    if row and row[0] <= end_slot and (not last or row[0]>last[0]):
        slot = row[0]
        snap = json.loads(row[1])
        at = snap["observed_at"]
        if slot > armed//HOUR and at//HOUR == slot and 0 <= now-at <= SPEC["max_decision_delay"]:
            update_weeks(db,src,slot)
            linked = bool(last and adjacent(prior["observed_at"],at) and prior["recorded_at"]<at)
            choose_now = slot<end_slot
            existing = account(prior.get("existing",{}),db,snap,linked,False,choose_now)
            cautious = account(prior.get("cautious",{}),db,snap,linked,True,choose_now)
            skips,pending = attribution(prior,snap,linked,choose_now)
            count = prior.get("observations",0)+1
            first_slot = armed//HOUR
            absent = max(0,slot-first_slot- count)
            paired = existing["equity"] is not None and cautious["equity"] is not None
            both_feeds = bool(set(snap["forecast"]) & set(rotation.EXPANDED_PAIRS) and
                              set(snap["forecast"]) & set(rotation.EXPANDED_EQUITIES))
            # Preserve the first observed choice with eligible forecasts on both feeds,
            # then append its actual next-hour execution and following-hour valuation.
            first_pair = prior.get("first_pair")
            if first_pair and "valuation" not in first_pair:
                step = slot-first_pair["slot"]
                if step == 1 and linked:
                    first_pair["fill"] = {k:v["fill"] for k,v in (("existing",existing),("cautious",cautious))}
                    first_pair["positions"] = {k:v["positions"] for k,v in (("existing",existing),("cautious",cautious))}
                elif step == 2 and linked and "positions" in first_pair:
                    first_pair["valuation"] = {k:rotation.value(pos,snap["books"]) for k,pos in first_pair["positions"].items()}
                else:
                    first_pair["valuation"] = {"unavailable":"missed consecutive quote"}
            if both_feeds and choose_now and first_pair is None:
                first_pair = dict(slot=slot, observed_at=at, existing=existing["decision"], cautious=cautious["decision"])
            prior = dict(first_pair=first_pair,slot=slot, observed_at=at,recorded_at=now,observations=count,
                         missed_slots=absent,paired_marks=prior.get("paired_marks",0)+int(paired),
                         joint_market_forecasts=prior.get("joint_market_forecasts",0)+int(both_feeds),
                         existing=existing,cautious=cautious,skips=skips,counterfactual=pending,
                         difference=cautious["equity"]-existing["equity"] if paired else None)
            db.execute("INSERT INTO rotation_duel VALUES(?,?)", (slot,encode(prior)))
    ended = now//HOUR>end_slot or prior.get("slot")==end_slot
    if ended:
        scored = sum(prior.get("skips",{}).get(k,0) for k in ("missed_winners","avoided_losses","ties"))
        valid = prior.get("slot")==end_slot and prior.get("difference") is not None and scored>0 and prior["joint_market_forecasts"]>0
        return dict(**state, **prior, state="finished" if valid else "inconclusive")
    return dict(**state, **prior, state="collecting" if prior else "awaiting first future quote")
