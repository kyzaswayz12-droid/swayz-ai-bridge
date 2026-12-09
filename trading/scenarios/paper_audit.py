"""Prospective, read-only analysis of paper choices in a separate research ledger."""
import json
import os
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import closing
from pathlib import Path

from . import continuous, input_audit, rotation_duel, trade_lessons, economic_shadow, intelligence_adapter, intelligence_cycle, intelligence_receipts
from .common import catalog
from .forward_btc import GRACE, walk
from .forward_ledger import encode, distinct_windows
from .forward_rotation import EXPANDED_FEES, rebalance, value
from .monthly_screen import POLICY, month_start

STATE = Path("/var/lib/swayz-paper-evidence")
PAPER = Path("/var/lib/swayz-continuous-learning/paper.sqlite3")
ROTATION = Path("/var/lib/swayz-expanded-paper/rotation.sqlite")


def readonly(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    return db


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value INTEGER);
        CREATE TABLE IF NOT EXISTS trials(seq INTEGER PRIMARY KEY, sid INTEGER, scope TEXT,
            issued INTEGER, entry INTEGER, due INTEGER, venue TEXT, quantity REAL, fee REAL,
            context TEXT, result TEXT);
        CREATE INDEX IF NOT EXISTS trial_scope ON trials(scope,issued,seq);
        CREATE INDEX IF NOT EXISTS pending_trials ON trials(due) WHERE result IS NULL;
        CREATE TABLE IF NOT EXISTS legs(seq INTEGER, action TEXT, at INTEGER, side TEXT,
            status TEXT, price REAL, PRIMARY KEY(seq,action));
        CREATE INDEX IF NOT EXISTS pending_legs ON legs(at) WHERE status IS NULL;
        CREATE TABLE IF NOT EXISTS shadow(scope TEXT,born INTEGER,n INTEGER,artifact TEXT,
            PRIMARY KEY(scope,born));
        CREATE TABLE IF NOT EXISTS switches(slot INTEGER PRIMARY KEY, result TEXT);
    """)


    trade_lessons.setup(db)
    input_audit.setup(db)
    rotation_duel.setup(db)


def arm(db, now):
    db.execute("INSERT OR IGNORE INTO settings VALUES('armed',?)", (now,))
    return db.execute("SELECT value FROM settings WHERE key='armed'").fetchone()[0]


def enroll(src, db, now, armed, intelligence=False, intelligence_choices=False):
    last = db.execute("SELECT value FROM settings WHERE key='cursor'").fetchone()
    cursor = last[0] if last else 0
    for r in src.execute("SELECT * FROM decisions WHERE seq>? AND issued>=? AND issued<=? ORDER BY seq", (cursor, armed, now)):
        cursor = r["seq"]
        plan = json.loads(r["plan"])
        actions = plan.get("actions", {})
        if plan.get("source") not in ("capture", "stage") or "enter" not in actions.values():
            continue
        venue = plan.get("venue") or (plan.get("policy") if actions.get("policy") == "enter" else plan.get("comparator"))
        if venue not in ("coinbase", "kraken") or plan.get("position_at_decision") == "long":
            continue
        q, fee = plan["quantity"], plan["fees"][venue]
        f = json.loads(r["features"])
        spread = f.get(venue + "_spread_bps", f.get("spread_bps"))
        pred = json.loads(r["prediction"])
        ctx = dict(spread_bps=spread, regime=plan.get("match_regime"), trigger=f.get("trigger"),
                   arm=plan.get("arm"), candidate=r["candidate"], prediction=pred.get("candidate"),
                   signal=plan.get("actions"), original_event=r["event"])
        ctx["issued_forecasts"] = trade_lessons.decision_forecasts(r)
        ctx["confirmed"] = f.get("confirmed")
        # Only use exact books the original paper adapter used to issue this decision.
        used = plan.get("input_clocks", {}).get("book_and_print_close")
        if r["sid"] in (0,51):
            used = plan.get("known_at")
        if used is not None:
            mark = src.execute("SELECT book FROM marks WHERE at=? AND venue=?", (used,venue)).fetchone()
            if mark:
                levels = json.loads(mark[0])
                ctx["thin_ask"] = float(levels["asks"][0][1]) < q
        bar = src.execute("SELECT data FROM bars WHERE topic='btc.hourly' AND at<=? AND received<=? AND at>? ORDER BY at DESC LIMIT 1",
                          (r["issued"],r["issued"],r["issued"]-3600)).fetchone()
        if bar:
            hour = json.loads(bar[0])
            move = hour["close"]/hour["open"]-1
            ctx["trend"] = "rising" if move>.001 else "falling" if move<-.001 else "sideways"
        fitted = db.execute("SELECT born,artifact FROM shadow WHERE scope=? AND born<? ORDER BY born DESC LIMIT 1",
                            (r["scope"], r["issued"])).fetchone()
        if fitted:
            model = json.loads(fitted["artifact"])
            ctx["action_downside_bps"] = model.get("downside")
            ctx.update(forecast_at=fitted["born"], forecast=model["actions"],
                       external_forecast=model["by_trigger"].get(str(ctx["trigger"])))
        db.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?,?,NULL)",
                   (cursor,r["sid"],r["scope"],r["issued"],r["entry"],r["due"],venue,q,fee,encode(ctx)))
        db.execute("INSERT INTO trade_lessons(seq) VALUES(?)", (cursor,))
        if intelligence:
            intelligence_adapter.observe_decision(db, r, int(time.time()))
            if intelligence_choices:
                intelligence_receipts.record(db, cursor)
        for action, at, side in (("enter",r["entry"],"asks"),("delay",r["entry"]+300,"asks"),("exit",r["due"],"bids")):
            state = "delay_after_exit" if action == "delay" and at >= r["due"] else None
            db.execute("INSERT INTO legs VALUES(?,?,?,?,?,NULL)", (cursor,action,at,side,state))
    db.execute("INSERT OR REPLACE INTO settings VALUES('cursor',?)", (cursor,))


def score(src, db, now):
    for leg in db.execute("""SELECT l.*,t.venue,t.quantity FROM legs l JOIN trials t USING(seq)
            WHERE status IS NULL AND at<=?""", (now,)).fetchall():
        mark = src.execute("SELECT book FROM marks WHERE venue=? AND at=?", (leg["venue"],leg["at"])).fetchone()
        px = None
        if mark:
            px = walk(json.loads(mark[0]), leg["side"], leg["quantity"])
            status = "filled" if px is not None else "insufficient_depth"
        elif now < leg["at"]+GRACE:
            continue
        else:
            status = "missing_book"
        db.execute("UPDATE legs SET status=?,price=? WHERE seq=? AND action=?", (status,px,leg["seq"],leg["action"]))
    for r in db.execute("""SELECT * FROM trials t WHERE result IS NULL AND due<=?
        AND NOT EXISTS(SELECT 1 FROM legs WHERE seq=t.seq AND status IS NULL)""", (now,)).fetchall():
        legs = {x["action"]:x for x in db.execute("SELECT * FROM legs WHERE seq=?", (r["seq"],))}
        fees = r["fee"]/10000
        prices = {"cash":0.0}
        for action in ("enter","delay"):
            buy, sell = legs[action]["price"], legs["exit"]["price"]
            prices[action] = 10000*(sell*(1-fees)/(buy*(1+fees))-1) if buy and sell else None
        ctx = json.loads(r["context"])
        # Two fixed filters on identical windows: stand aside on spreads over 10 bp,
        # and, for the cross-market studies, require the original external trigger.
        prices["spread_filter"] = (None if ctx["spread_bps"] is None else
                                   0.0 if ctx["spread_bps"]>10 else prices["enter"])
        if ctx.get("thin_ask") is not None:
            prices["depth_filter"] = 0.0 if ctx["thin_ask"] else prices["enter"]
        if ctx.get("confirmed") is not None:
            prices["venue_confirmation"] = prices["enter"] if ctx["confirmed"] else 0.0
        if r["sid"] in (61,66) and ctx["trigger"] is not None:
            prices["external_filter"] = prices["enter"] if ctx["trigger"] else 0.0
        result = dict(net_bps=prices, learned_at=now, execution={k:v["status"] for k,v in legs.items()})
        db.execute("UPDATE trials SET result=? WHERE seq=?", (encode(result),r["seq"]))


def coverage(src, now):
    live = continuous.status(src, now, detail=True)
    ready = set(r[0] for r in src.execute("SELECT scope FROM monthly_screen WHERE month=? AND json_extract(report,'$.passed')=1", (str(month_start(now)),)))
    groups = defaultdict(list)
    from itertools import groupby
    query = """SELECT sid,scope,issued,due,seq FROM decisions JOIN outcomes USING(seq)
        WHERE status='complete' AND learned_at<=? ORDER BY scope,issued,seq"""
    for scope, rows in groupby(src.execute(query,(now,)),key=lambda r:r["scope"]):
        windows = deque(distinct_windows(rows),maxlen=4096)
        if windows:
            groups[windows[0]["sid"]].append(dict(scope=scope, windows=len(windows),
                dates=len({r["issued"]//86400 for r in windows}), monthly_screen=scope in ready))
    totals = dict(src.execute("SELECT sid,count(*) FROM decisions JOIN outcomes USING(seq) WHERE status='incomplete' GROUP BY sid"))
    out = []
    for sid, spec in catalog().items():
        state = live["scenarios"][sid]
        missing = state["missing_inputs"]
        why = ("deferred" if sid in live["deferred_connector_ids"] else "missing inputs" if missing
               else "observed" if state["decisions"] else "awaiting qualifying event or matched inputs")
        out.append(dict(id=sid,name=spec["name"],hypothesis=spec["hypothesis"],comparator=spec["comparator"],
                        status=why,missing=missing,decisions=state["decisions"],incomplete=totals.get(sid,0),
                        scopes=groups[sid]))
    return out


def switches(db, src, armed):
    last = db.execute("SELECT max(slot) FROM switches").fetchone()[0]
    start = max(armed//3600, last or 0)
    prior = None
    for row in src.execute("SELECT slot,report FROM rotation WHERE slot>=? ORDER BY slot", (start,)):
        snap = json.loads(row["report"])
        if prior and prior["observed_at"]>=armed and row["slot"]==prior["observed_at"]//3600+1 and abs(snap["observed_at"]-prior["observed_at"]-3600)<=300:
            acct = prior["accounts"]["all"]
            before = acct["pre_fill_positions"]
            cash, status = rebalance(before, {"cash":1}, prior["books"], EXPANDED_FEES)
            result = dict(fill=acct["fill"], chosen=value(acct["positions"],snap["books"]),
                          held=value(before,snap["books"]), cash=cash.get("cash") if status=="filled" else None,
                          decision_reason=acct["decision_reason"])
            db.execute("INSERT OR IGNORE INTO switches VALUES(?,?)",(row["slot"],encode(result)))
        prior = snap


def rank(scope):
    return min(1,scope["windows"]/POLICY["training"]["min_nonoverlap"]) + min(1,scope["dates"]/POLICY["training"]["min_utc_dates"])


def run(now, intelligence=False, intelligence_refit=False, intelligence_choices=False):
    if intelligence_choices and not intelligence_refit:
        raise ValueError('research choices require research refitting')
    if intelligence_refit and not intelligence:
        raise ValueError('research refit requires intelligence recording')
    with closing(sqlite3.connect(STATE/"evidence.sqlite")) as db, closing(readonly(PAPER)) as src:
        db.row_factory = sqlite3.Row
        setup(db)
        if intelligence:
            intelligence_adapter.setup(db)
        if intelligence_refit:
            intelligence_cycle.setup(db)
        if intelligence_choices:
            intelligence_receipts.setup(db)
        with db:
            armed = arm(db,now)
            rotation_duel.register(db,now)
            input_audit.inspect_failures(src,db,now)
            stage_inputs = input_audit.summary(db)
            block_preview = input_audit.preview(src,db,now)
            enroll(src,db,now,armed,intelligence=intelligence,intelligence_choices=intelligence_choices)
            score(src,db,now)
            trade_lessons.settle(src,db,now)
            if intelligence:
                intelligence_adapter.observe_settlements(db, int(time.time()))
            if intelligence_refit:
                intelligence_cycle.tick(db, int(time.time()))
            previous = db.execute("SELECT value FROM settings WHERE key='fit_day'").fetchone()
            if previous is None or previous[0] < now//86400:
                train_shadows(db,now)
                db.execute("INSERT OR REPLACE INTO settings VALUES('fit_day',?)",(now//86400,))
        try:
            with closing(readonly(ROTATION)) as rotation, db:
                switches(db,rotation,armed)
                duel = rotation_duel.observe(db,rotation,now)
        except sqlite3.OperationalError as exc:
            rotation_status = str(exc)
            duel = dict(state="rotation ledger unavailable")
        else:
            rotation_status = "available"
        catalog_rows = coverage(src, now)
        lessons = trade_lessons.summary(src,db,now)
        src.commit()  # Release the live ledger snapshot before summarizing the separate audit.
        leaders = sorted(((r,s) for r in catalog_rows for s in r["scopes"]),
                         key=lambda pair:rank(pair[1]),reverse=True)
        top = []
        for r,s in leaders:
            if r["id"] not in [x["id"] for x in top]:
                top.append(dict(id=r["id"],name=r["name"],**s))
            if len(top)==5:
                break
        report = dict(at=now, stage_inputs=stage_inputs, block_preview=block_preview, duel=duel, lessons=lessons, armed=armed, catalogue=catalog_rows, leaders=top,
                      shadow_models=db.execute("SELECT count(*) FROM shadow").fetchone()[0], rotation=rotation_status, switches=db.execute("SELECT count(*) FROM switches").fetchone()[0],
                      trials=db.execute("SELECT count(*) FROM trials").fetchone()[0])
        switch_scores = [json.loads(row[0]) for row in db.execute("SELECT result FROM switches")]
        comparable = [r for r in switch_scores if all(r[k] is not None for k in ("held","chosen","cash"))]
        report["switch_comparison"] = dict(paired=len(comparable), unavailable=len(switch_scores)-len(comparable),
            chosen_minus_hold_usd=sum(r["chosen"]-r["held"] for r in comparable),
            chosen_minus_cash_usd=sum(r["chosen"]-r["cash"] for r in comparable))
        report.update(performance=performance(db),size_comparisons=size_comparisons(db),stress=stress_tests())
        try:
            previous_economics = json.loads((STATE/"coverage.json").read_text()).get("economics")
        except (OSError, ValueError, AttributeError):
            previous_economics = None
        report["economics"] = economic_shadow.refresh_reporting(db, previous_economics, now)
        if intelligence:
            report["training_intelligence"] = intelligence_adapter.report(db, int(time.time()))
            if intelligence_refit:
                report["training_intelligence"]["model_cycle"] = intelligence_cycle.report(db, int(time.time()))
                report["training_intelligence"]["training_enabled"] = True
            if intelligence_choices:
                report["training_intelligence"]["prospective_choices"] = intelligence_receipts.report(db, int(time.time()))
        tmp = STATE/"coverage.tmp"
        tmp.write_text(encode(report))
        os.replace(tmp,STATE/"coverage.json")


def independent(db, scope):
    rows = db.execute("""SELECT * FROM trials WHERE scope=? AND result IS NOT NULL
        AND json_extract(result,'$.net_bps.enter') IS NOT NULL
        AND json_extract(result,'$.net_bps.delay') IS NOT NULL ORDER BY issued,seq""", (scope,))
    return distinct_windows(rows)


def train_shadows(db, now):
    """Fit paired mean returns for three actions on mature, independent windows."""
    policy = POLICY["training"]
    for (scope,) in db.execute("SELECT DISTINCT scope FROM trials"):
        rows = list(independent(db,scope))
        if len(rows)<policy["min_nonoverlap"] or len({r["issued"]//86400 for r in rows})<policy["min_utc_dates"]:
            continue
        last = db.execute("SELECT born FROM shadow WHERE scope=? ORDER BY born DESC LIMIT 1",(scope,)).fetchone()
        if last and sum(json.loads(r["result"])["learned_at"]>last[0] for r in rows)<policy["min_new_for_refit"]:
            continue
        totals = dict(enter=0.,delay=0.,cash=0.)
        downside = dict.fromkeys(totals,0.)
        triggered = defaultdict(list)
        for r in rows:
            gains = json.loads(r["result"])["net_bps"]
            for action in totals:
                totals[action] += gains[action]
                downside[action] += max(0.,-gains[action])
            signal = json.loads(r["context"])["trigger"]
            if signal is not None:
                triggered[str(signal)].append(gains["enter"])
        artifact = dict(actions={k:v/len(rows) for k,v in totals.items()},
                        downside={k:v/len(rows) for k,v in downside.items()},
                        by_trigger={k:sum(v)/len(v) for k,v in triggered.items()})
        db.execute("INSERT INTO shadow VALUES(?,?,?,?)",(scope,now,len(rows),encode(artifact)))


def performance(db):
    """Separate paired net returns, incomplete observations and out-of-sample scores."""
    groups = {}
    for (scope,) in db.execute("SELECT DISTINCT scope FROM trials"):
        stats = dict(n=0,enter_bps=0.,delay_bps=0.,missed_winners=0,avoided_losses=0,
                     filtered_pairs=0,filters={},confidence={},regimes={},external_pairs=0,
                     btc_only_absolute_error=0.,external_absolute_error=0.,
                     shadow_gain_bps=0.,shadow_decisions=0,worst_drawdown_pct=0.)
        equity = peak = 1.
        for r in independent(db,scope):
            c = json.loads(r["context"])
            gains = json.loads(r["result"])["net_bps"]
            gain = gains["enter"]
            stats["n"] += 1
            stats["enter_bps"] += gain
            stats["delay_bps"] += gains["delay"]
            if c["spread_bps"] is not None and c["spread_bps"]>10:
                stats["filtered_pairs"] += 1
                stats["missed_winners"] += int(gain>0)
                stats["avoided_losses"] += int(gain<0)
            for name in ("spread_filter","depth_filter","venue_confirmation","external_filter"):
                filtered = gains.get(name)
                if filtered is None:
                    continue
                summary = stats["filters"].setdefault(name,dict(pairs=0,delta_bps=0.,missed_winners=0,avoided_losses=0))
                summary["pairs"] += 1
                summary["delta_bps"] += filtered-gain
                summary["missed_winners"] += int(filtered==0 and gain>0)
                summary["avoided_losses"] += int(filtered==0 and gain<0)
            regime = encode([c.get("trend","unknown"),c["regime"]])
            cell = stats["regimes"].setdefault(regime,[0,0.])
            cell[0] += 1
            cell[1] += gain
            if "forecast" in c:
                forecast = c["forecast"]
                action = max(("cash","enter","delay"),key=forecast.get)
                pnl = gains[action]
                stats["shadow_decisions"] += 1
                stats["shadow_gain_bps"] += pnl
                equity *= 1+pnl/10000
                peak = max(peak,equity)
                stats["worst_drawdown_pct"] = max(stats["worst_drawdown_pct"],100*(1-equity/peak))
                band = "nonpositive" if forecast["enter"]<=0 else "under_10bps" if forecast["enter"]<10 else "at_least_10bps"
                bucket = stats["confidence"].setdefault(band,[0,0.])
                bucket[0] += 1
                bucket[1] += gain
                if c.get("action_downside_bps") is not None:
                    scores = stats.setdefault("forecast_accuracy", {}).setdefault(band,
                        dict(n=0,predicted_edge_sum=0.,realized_edge_sum=0.,predicted_downside_sum=0.,realized_downside_sum=0.))
                    scores["n"] += 1
                    scores["predicted_edge_sum"] += forecast["enter"]
                    scores["realized_edge_sum"] += gain
                    scores["predicted_downside_sum"] += c["action_downside_bps"]["enter"]
                    scores["realized_downside_sum"] += max(0.,-gain)
                if c.get("external_forecast") is not None:
                    stats["external_pairs"] += 1
                    stats["btc_only_absolute_error"] += abs(forecast["enter"]-gain)
                    stats["external_absolute_error"] += abs(c["external_forecast"]-gain)
        stats["coverage_failures"] = dict(db.execute("""SELECT status,count(*) FROM legs JOIN trials USING(seq)
            WHERE scope=? AND status IS NOT NULL AND status!='filled' GROUP BY status""",(scope,)))
        stats["resolved"] = db.execute("SELECT count(*) FROM trials WHERE scope=? AND result IS NOT NULL",(scope,)).fetchone()[0]
        groups[scope] = stats
    return groups


def size_comparisons(db):
    """Compare only simultaneous fills across sizes for the same registered decision."""
    from itertools import groupby
    rows = db.execute("""SELECT sid,issued,entry,due,venue,quantity,fee,
        json_extract(context,'$.original_event') AS event,
        json_extract(result,'$.net_bps.enter') AS pnl FROM trials WHERE result IS NOT NULL
        ORDER BY sid,issued,entry,due,venue,fee,event,quantity""")
    totals = {}
    for key, group in groupby(rows,key=lambda r:tuple(r[k] for k in ("sid","issued","entry","due","venue","fee","event"))):
        group = list(group)
        for small,large in zip(group,group[1:]):
            if small["quantity"] == large["quantity"]:
                continue
            label = encode([key[0],key[4],key[5],small["quantity"],large["quantity"]])
            out = totals.setdefault(label,dict(paired=0,unpriced=0,larger_minus_smaller_bps=0.))
            if small["pnl"] is None or large["pnl"] is None:
                out["unpriced"] += 1
            else:
                out["paired"] += 1
                out["larger_minus_smaller_bps"] += large["pnl"]-small["pnl"]
    return totals


def stress_tests():
    """Deterministic liquidity, outage and correlated-loss fixtures, outside training."""
    holdings = {"BTC":.005,"ETH":.1}
    books = {"BTC":[100000.,100010.,1,1,1],"ETH":[2000.,2001.,10,10,1]}
    thin = dict(books, BTC=[100000.,100010.,.001,1,1])
    observed = {}
    for label,available in (("disconnect",{}),("partial_bid_size",thin)):
        pos,reason = rebalance(holdings,{"cash":1.},available,EXPANDED_FEES)
        observed[label] = dict(fill=reason,held=pos==holdings)
    from .forward_rotation import tick
    with closing(sqlite3.connect(":memory:")) as fixture:
        replay = tick(fixture, 3600, books, {})
    observed["stale_quotes"] = dict(accepted=len(replay["books"]),reasons=replay["unavailable"])
    shocked = {k:[v[0]*.8,v[1]*.8,*v[2:]] for k,v in books.items()}
    observed["simultaneous_20pct_gap"] = dict(before=value(holdings,books),after=value(holdings,shocked))
    return observed


if __name__ == "__main__":
    run(int(time.time()))
