"""Independent bounded prospective input capture prototype.

Reads the source decision ledger only; writes to a distinct research database.
No settlement, forecasting, training, timer installation or trading authority.
"""
import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from contextlib import closing
from . import intelligence_evidence as evidence

MAX_BATCH=1000


def setup(dst):
    evidence.setup(dst)
    dst.execute("""CREATE TABLE IF NOT EXISTS fast_capture_state(
        id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS fast_capture_anchor(
        id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL, digest TEXT NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS fast_capture_fault(
        id INTEGER PRIMARY KEY CHECK(id=1), reason TEXT NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS fast_capture_log(
        seq INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL,
        reason TEXT NOT NULL, lead_seconds INTEGER NOT NULL)""")


def fingerprint(row):
    return hashlib.sha256(evidence.canonical(dict(row)).encode()).hexdigest()


def anchor(dst,row):
    dst.execute("INSERT OR REPLACE INTO fast_capture_anchor VALUES(1,?,?)",
                (row["seq"],fingerprint(row)))


def fault(dst,cursor,reason):
    dst.execute("INSERT OR IGNORE INTO fast_capture_fault VALUES(1,?)",(reason,))
    return dict(state=reason,cursor=cursor,scanned=0,captured=0,late=0)


def supported(row):
    plan=json.loads(row["plan"])
    actions=plan.get("actions",{})
    venue=plan.get("venue") or (plan.get("policy") if actions.get("policy")=="enter" else plan.get("comparator"))
    return (plan.get("source") in ("capture","stage") and "enter" in actions.values()
            and venue in ("coinbase","kraken") and plan.get("position_at_decision")!="long")


def tick(src,dst,clock=time.time,limit=MAX_BATCH,on_capture=None):
    if src is dst or type(limit) is not int or not 1<=limit<=MAX_BATCH:
        raise ValueError("invalid capture configuration")
    if src.execute("PRAGMA query_only").fetchone()[0]!=1:
        raise ValueError("source must be query-only")
    setup(dst)
    with dst:
        dst.execute("BEGIN IMMEDIATE")
        state=dst.execute("SELECT cursor FROM fast_capture_state WHERE id=1").fetchone()
        latched=dst.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
        if latched:
            return dict(state=latched[0],cursor=state[0] if state else 0,scanned=0,captured=0,late=0)
        if state is None:
            # Explicitly begin prospectively, even if recent old entries remain open.
            last=src.execute("SELECT * FROM decisions ORDER BY seq DESC LIMIT 1").fetchone()
            cursor=last["seq"] if last else 0
            if last is not None:
                anchor(dst,last)
            dst.execute("INSERT INTO fast_capture_state VALUES(1,?)",(cursor,))
            return dict(state="armed",cursor=cursor,scanned=0,captured=0,late=0)
        cursor=state[0]
        highwater=src.execute("SELECT coalesce(max(seq),0) FROM decisions").fetchone()[0]
        if highwater<cursor:
            return fault(dst,cursor,"source_highwater_regressed")
        if cursor:
            saved=dst.execute("SELECT seq,digest FROM fast_capture_anchor WHERE id=1").fetchone()
            original=src.execute("SELECT * FROM decisions WHERE seq=?",(cursor,)).fetchone()
            if saved is None or saved[0]!=cursor:
                return fault(dst,cursor,"source_anchor_unverified")
            if original is None or fingerprint(original)!=saved[1]:
                return fault(dst,cursor,"source_anchor_changed")
        records=src.execute("SELECT * FROM decisions WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?",(cursor,highwater,limit)).fetchall()
        counts=dict(state="observed",scanned=0,captured=0,late=0,unsupported=0)
        for row in records:
            now=int(clock())
            if row["issued"]>now:
                # Do not advance beyond a decision from a future source clock.
                counts["state"]="future_source_clock"
                break
            if supported(row):
                accepted=evidence.capture(dst,row,now)
                if accepted and on_capture is not None:
                    on_capture(dst,row["seq"],clock)
                reason="captured" if accepted else "late_or_invalid"
                counts["captured" if accepted else "late"]+=1
                dst.execute("INSERT INTO fast_capture_log VALUES(?,?,?,?)",
                            (row["seq"],now,reason,row["entry"]-now))
            else:
                counts["unsupported"]+=1
            counts["scanned"]+=1
            cursor=row["seq"]
            anchor(dst,row)
        dst.execute("UPDATE fast_capture_state SET cursor=? WHERE id=1",(cursor,))
        return dict(counts,cursor=cursor)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("destination",type=Path)
    args=p.parse_args()
    source,destination=args.source.resolve(),args.destination.resolve()
    if source==destination or (destination.exists() and source.samefile(destination)):
        p.error("destination must be a distinct research database")
    # Refuse an existing unrelated database; do not install or schedule anything.
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=2)) as src:
        src.row_factory=sqlite3.Row
        src.execute("PRAGMA query_only=ON")
        with closing(sqlite3.connect(destination,timeout=2)) as dst:
            tables={r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and "fast_capture_state" not in tables:
                p.error("destination is not a fast-capture research database")
            print(json.dumps(tick(src,dst),allow_nan=False))


if __name__=="__main__":
    main()
