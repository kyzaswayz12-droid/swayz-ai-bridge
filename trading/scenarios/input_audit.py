"""Attribute native stage failures and quantify the registered block exclusion."""
import json
from collections import Counter

from . import forward_stage, monthly_screen
from .forward_ledger import encode

GENERIC = "missing_covered_books_signed_flow_or_depth"


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS stage_inputs(
        seq INTEGER PRIMARY KEY, sid INTEGER, learned INTEGER, origin TEXT, inputs TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS screen_preview(
        month INTEGER PRIMARY KEY, cutoff INTEGER, report TEXT)""")


def inspect_failures(src, db, now):
    since = db.execute("SELECT max(learned) FROM stage_inputs").fetchone()[0] or 0
    query = """SELECT d.seq,d.sid,d.entry,d.due,d.plan,o.detail,o.learned_at
        FROM outcomes o JOIN decisions d USING(seq) WHERE o.status='incomplete'
        AND json_extract(o.detail,'$.reason')=? AND o.learned_at BETWEEN ? AND ? ORDER BY o.learned_at,d.seq"""
    for r in src.execute(query, (GENERIC, max(0, since-3600), now)):
        if db.execute("SELECT 1 FROM stage_inputs WHERE seq=?", (r["seq"],)).fetchone():
            continue
        inputs = json.loads(r["detail"]).get("inputs")
        if inputs is not None:
            origin = "at_settlement"
        elif r["entry"] < now - 2*86400:
            origin, inputs = "outside_retention", []
        else:
            inputs = []
            priced = forward_stage.price_study(src, r, json.loads(r["plan"]), inputs)
            origin = "reconstructed" if priced is None and inputs else "unresolved"
            if origin == "unresolved":
                inputs = []
        db.execute("INSERT INTO stage_inputs VALUES(?,?,?,?,?)",
                   (r["seq"],r["sid"],r["learned_at"],origin,encode(inputs)))


def summary(db):
    classes, origins, inputs = Counter(), Counter(), Counter()
    latest = None
    for seq, sid, learned, origin, raw in db.execute("SELECT * FROM stage_inputs ORDER BY learned,seq"):
        details = json.loads(raw)
        origins[origin] += 1
        kinds = {"depth" if d["cause"] == "insufficient_visible_depth" else "coverage" for d in details}
        classes["+".join(sorted(kinds)) or "unknown"] += 1
        for key in {(d["venue"], d["input"], d["cause"]) for d in details}:
            inputs["/".join(key)] += 1
        if details:
            latest = dict(seq=seq, sid=sid, learned_at=learned, origin=origin, **details[0])
    return dict(outcomes=dict(classes), provenance=dict(origins), inputs=dict(inputs), latest=latest)


def preview(src, db, cutoff):
    month = monthly_screen.month_start(cutoff)
    prev = db.execute("SELECT cutoff,report FROM screen_preview WHERE month=?", (month,)).fetchone()
    if prev and prev[0]//3600 == cutoff//3600:
        return json.loads(prev[1])
    scopes = {}
    for (scope,) in src.execute("SELECT DISTINCT scope FROM decisions WHERE issued>=? AND due<?", (month,cutoff)):
        rows = monthly_screen.records(src, scope, month, cutoff)
        scopes[scope] = monthly_screen.block_impact(*monthly_screen.matching_groups(rows))
    report = dict(month=month, as_of=cutoff, scopes=scopes,
                  excluded=sum(i["excluded"] for i in scopes.values()),
                  retained=sum(i["retained"] for i in scopes.values()))
    db.execute("INSERT OR REPLACE INTO screen_preview VALUES(?,?,?)", (month,cutoff,encode(report)))
    return report
