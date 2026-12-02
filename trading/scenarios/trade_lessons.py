"""Explain individual observed BTC paper trades without changing their targets."""
import json

from .forward_btc import GRACE, mid, walk
from .forward_ledger import distinct_windows, encode


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS trade_lessons(
            seq INTEGER PRIMARY KEY REFERENCES trials(seq), detail TEXT);
        CREATE INDEX IF NOT EXISTS lessons_pending ON trade_lessons(seq) WHERE detail IS NULL;
        CREATE TABLE IF NOT EXISTS lesson_marks(
            venue TEXT, quantity REAL, at INTEGER, midpoint REAL, bid REAL, ask REAL,
            sale REAL, PRIMARY KEY(venue,quantity,at));
    """)


def decision_forecasts(row):
    predictions = json.loads(row["prediction"])
    return {
        role: dict(model=row[role], issued=row["issued"],
                   advantage_bps=predictions[role][0], downside_bps=predictions[role][1])
        for role in ("candidate", "incumbent") if row[role] is not None
    }


def cache_marks(src, db, now):
    # Several overlapping decisions can use the same executable minute quote.
    active = db.execute("""
        SELECT venue,quantity,min(entry) FROM trials JOIN trade_lessons USING(seq)
        WHERE detail IS NULL GROUP BY venue,quantity""").fetchall()
    for venue, quantity, start in active:
        clocks = src.execute("SELECT at FROM marks WHERE venue=? AND at BETWEEN ? AND ? ORDER BY at",
                            (venue, max(start, now-2*86400), now))
        seen = {r[0] for r in db.execute("SELECT at FROM lesson_marks WHERE venue=? AND quantity=? AND at>=?",
                                          (venue,quantity,max(start,now-2*86400)))}
        for (at,) in clocks:
            if at in seen:
                continue
            raw = src.execute("SELECT book FROM marks WHERE at=? AND venue=?", (at,venue)).fetchone()[0]
            book = json.loads(raw)
            db.execute("INSERT INTO lesson_marks VALUES(?,?,?,?,?,?,?)", (
                venue, quantity, at, mid(book), float(book["bids"][0][0]),
                float(book["asks"][0][0]), walk(book, "bids", quantity)))


def bps(buy, sell):
    return 10000*(sell/buy-1)


def net_bps(buy, sell, fee):
    return bps(buy*(1+fee/10000), sell*(1-fee/10000))


def explain(db, trial, action, legs):
    entry, exit_leg = legs[action], legs["exit"]
    buy, sell = entry["price"], exit_leg["price"]
    at, end, fee = entry["at"], exit_leg["at"], trial["fee"]
    evidence = {"entry": entry["status"], "exit": exit_leg["status"]}
    lesson = {"evidence": evidence}
    if buy is None:
        return lesson
    rows = db.execute("SELECT * FROM lesson_marks WHERE venue=? AND quantity=? AND at BETWEEN ? AND ? ORDER BY at",
                      (trial["venue"],trial["quantity"],at,end)).fetchall()
    expected = (end-at)//60+1
    priced = [r for r in rows if r["sale"] is not None]
    path = dict(expected_minutes=expected, missing_minutes=expected-len(rows),
                insufficient_depth_minutes=len(rows)-len(priced), priced_minutes=len(priced))
    if priced:
        for label, r in (("best",max(priced,key=lambda x:x["sale"])),
                         ("worst",min(priced,key=lambda x:x["sale"]))):
            path[label] = dict(at=r["at"], executable_sale_price=r["sale"],
                               net_bps=net_bps(buy,r["sale"],fee))
    lesson["observed_path"] = path
    if sell is None:
        return lesson
    net = net_bps(buy,sell,fee)
    lesson["outcome"] = "loss" if net<0 else "win" if net>0 else "flat"
    lesson["net_bps"] = net
    if rows and rows[0]["at"]==at and rows[-1]["at"]==end:
        first, last = rows[0], rows[-1]
        move = bps(first["midpoint"],last["midpoint"])
        touch = bps(first["ask"],last["bid"])
        gross = bps(buy,sell)
        # Components telescope exactly to the existing net return.
        lesson["attribution_bps"] = dict(midpoint_move=move, spread_cost=move-touch,
                                         size_cost=touch-gross, fee_cost=gross-net)
    return lesson


def settle(src, db, now):
    cache_marks(src, db, now)
    rows = db.execute("""SELECT trials.* FROM trade_lessons JOIN trials USING(seq)
                         WHERE detail IS NULL AND result IS NOT NULL AND due<=?""",(now,)).fetchall()
    for r in rows:
        legs = {leg["action"]:leg for leg in db.execute("SELECT * FROM legs WHERE seq=?", (r["seq"],))}
        result = {action:explain(db,r,action,legs) for action in ("enter","delay")}
        if now < r["due"]+GRACE and any(trade.get("observed_path",{}).get("missing_minutes") for trade in result.values()):
            continue
        db.execute("UPDATE trade_lessons SET detail=? WHERE seq=?", (encode(result),r["seq"]))
    # Retain sampled marks through settlement, including studies longer than raw retention.
    db.execute("""DELETE FROM lesson_marks WHERE at < COALESCE(
        (SELECT min(entry) FROM trials JOIN trade_lessons USING(seq) WHERE detail IS NULL), ?)""",
        (now-2*86400,))


def forecast_review(src, now):
    """Score frozen predictions against their actual policy and comparator targets."""
    from itertools import groupby
    query = """SELECT d.*,o.policy,o.control FROM outcomes o JOIN decisions d USING(seq)
        WHERE o.status='complete' AND o.learned_at<=? AND (candidate IS NOT NULL OR incumbent IS NOT NULL)
        ORDER BY scope,issued,seq"""
    review = {}
    for scope, rows in groupby(src.execute(query,(now,)), key=lambda r:r["scope"]):
        buckets = {}
        for row in distinct_windows(rows):
            edge = row["policy"]-row["control"]
            downside = max(0.,-row["policy"])
            for role, pred in decision_forecasts(row).items():
                expected = pred["advantage_bps"]
                band = "nonpositive" if expected<=0 else "under_10bps" if expected<10 else "at_least_10bps"
                key = encode([role,pred["model"],band])
                cell = buckets.setdefault(key,dict(n=0, predicted_edge_sum=0., realized_edge_sum=0.,
                    predicted_downside_sum=0., realized_downside_sum=0.))
                cell["n"] += 1
                cell["predicted_edge_sum"] += expected
                cell["realized_edge_sum"] += edge
                cell["predicted_downside_sum"] += pred["downside_bps"]
                cell["realized_downside_sum"] += downside
        review[scope] = buckets
    return review


def summary(src, db, now):
    counted = dict(src.execute("""SELECT coalesce(json_extract(detail,'$.reason'),'unspecified'),count(*)
                                  FROM outcomes WHERE status='incomplete' GROUP BY 1"""))
    cost_reversed = db.execute("""SELECT count(*) FROM trade_lessons
        WHERE json_extract(detail,'$.enter.attribution_bps.midpoint_move')>0
        AND json_extract(detail,'$.enter.net_bps')<0""").fetchone()[0]
    latest = db.execute("""SELECT t.sid,t.venue,t.quantity,t.entry,t.context,l.detail FROM trade_lessons l
        JOIN trials t USING(seq) WHERE l.detail IS NOT NULL ORDER BY t.due DESC,t.seq DESC LIMIT 1""").fetchone()
    return dict(recorded=db.execute("SELECT count(*) FROM trade_lessons WHERE detail IS NOT NULL").fetchone()[0],
                cost_reversed=cost_reversed, incomplete_reasons=counted, forecast_review=forecast_review(src,now),
                latest=(dict(sid=latest["sid"],venue=latest["venue"],size=latest["quantity"],
                             forecasts=json.loads(latest["context"]).get("issued_forecasts",{}),
                             entry=latest["entry"],actions=json.loads(latest["detail"])) if latest else None))
