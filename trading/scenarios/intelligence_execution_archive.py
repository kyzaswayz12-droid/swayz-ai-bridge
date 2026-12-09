"""Isolated prospective matched-book evidence archive, not an execution engine.

Explicitly register captured opportunities before entry. Import retained source
minute marks with their actual archive observation time (not the market clock).
No account evidence, maker fills, scheduler, or production-ledger writes.
"""
import hashlib
import json
import os
from pathlib import Path
from .intelligence_evidence import canonical
from .intelligence_fee_tiers import number

VENUES=("coinbase","kraken")
TABLES=("execution_registrations","execution_book_marks")


def digest(payload):
    return hashlib.sha256(canonical(payload).encode()).hexdigest()


def path(db):
    rows=db.execute("PRAGMA database_list").fetchall()
    return next((r[2] for r in rows if r[1]=="main"),"")


def guard(research,source,dst):
    if len({id(research),id(source),id(dst)})!=3:
        raise ValueError("distinct connections required")
    if any(d.execute("PRAGMA query_only").fetchone()[0]!=1 for d in (research,source)):
        raise ValueError("both sources must be query-only")
    paths=[path(d) for d in (research,source,dst)]
    for i,a in enumerate(paths):
        for b in paths[i+1:]:
            if a and b and (Path(a).resolve()==Path(b).resolve() or os.path.samefile(a,b)):
                raise ValueError("distinct database files required")
    if dst.execute("PRAGMA query_only").fetchone()[0]:
        raise ValueError("destination must be writable")
    existing={r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if existing-set((*TABLES,"execution_archive_cursor","execution_pending_marks","execution_registration_cursor","execution_registration_anchor","execution_trial")):
        raise ValueError("destination must be a dedicated execution archive")


def setup(dst):
    dst.execute("""CREATE TABLE IF NOT EXISTS execution_registrations(
        seq INTEGER PRIMARY KEY, registered_at INTEGER NOT NULL, entry_at INTEGER NOT NULL,
        due_at INTEGER NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS execution_book_marks(
        venue TEXT NOT NULL, at INTEGER NOT NULL, observed_at INTEGER NOT NULL,
        payload TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(venue,at))""")
    dst.execute("""CREATE TABLE IF NOT EXISTS execution_archive_cursor(
        id INTEGER PRIMARY KEY CHECK(id=1), at INTEGER NOT NULL, venue TEXT NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS execution_registration_cursor(
        id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL)""")
    dst.execute("""CREATE TABLE IF NOT EXISTS execution_registration_anchor(
        id INTEGER PRIMARY KEY CHECK(id=1), seq INTEGER NOT NULL, digest TEXT NOT NULL)""")
    # Maintain a dedicated work queue instead of rebuilding the union of every
    # historical entry and exit on each tick. Reconcile existing archives once.
    if not dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_pending_marks'").fetchone():
        dst.execute("""CREATE TABLE execution_pending_marks(
            at INTEGER NOT NULL, venue TEXT NOT NULL, PRIMARY KEY(at,venue)) WITHOUT ROWID""")
        dst.execute("""INSERT INTO execution_pending_marks
            WITH times(at) AS (SELECT entry_at FROM execution_registrations
                UNION SELECT due_at FROM execution_registrations),
            venues(venue) AS (VALUES ('coinbase'),('kraken'))
            SELECT times.at,venues.venue FROM times CROSS JOIN venues
            LEFT JOIN execution_book_marks m ON m.at=times.at AND m.venue=venues.venue
            WHERE m.at IS NULL""")
    for table in TABLES:
        key="seq=NEW.seq" if table==TABLES[0] else "venue=NEW.venue AND at=NEW.at"
        dst.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_duplicate BEFORE INSERT ON {table}
            WHEN EXISTS(SELECT 1 FROM {table} WHERE {key})
            BEGIN SELECT RAISE(ABORT,'duplicate execution evidence'); END""")
        for op in ("UPDATE","DELETE"):
            dst.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{op.lower()} BEFORE {op} ON {table}
                BEGIN SELECT RAISE(ABORT,'append-only execution evidence'); END""")


def tick(research,source,dst,now,limit=1000):
    if type(now) is not int or type(limit) is not int or not 1<=limit<=1000:
        raise ValueError("invalid archive clock or batch limit")
    guard(research,source,dst)
    counts=dict(registered=0,unsupported=0,marks_archived=0,missing_marks=0)
    with dst:
        dst.execute("BEGIN IMMEDIATE")
        setup(dst)
        # Capture ledger sequence numbers are append-only and monotonic.
        # Scan bounded new rows, including unsupported and late rows, rather
        # than repeatedly parsing every historical JSON payload.
        state=dst.execute("SELECT seq FROM execution_registration_cursor WHERE id=1").fetchone()
        cursor=state[0] if state else 0
        highwater=research.execute("SELECT coalesce(max(seq),0) FROM intelligence_inputs").fetchone()[0]
        if highwater<cursor:
            raise ValueError("research input highwater regressed")
        anchor=dst.execute("SELECT seq,digest FROM execution_registration_anchor WHERE id=1").fetchone()
        if cursor:
            prior=research.execute("SELECT observed_at,payload,digest FROM intelligence_inputs WHERE seq=?",(cursor,)).fetchone()
            if anchor is None or anchor[0]!=cursor or prior is None:
                raise ValueError("research registration anchor unavailable")
            if digest([cursor,prior[0],json.loads(prior[1])])!=prior[2] or anchor[1]!=prior[2]:
                raise ValueError("research registration anchor changed")
        elif anchor is not None:
            raise ValueError("unexpected research registration anchor")
        counts.update(registration_scanned=0,registration_late=0)
        rows=research.execute("""SELECT seq,observed_at,payload,digest FROM intelligence_inputs
            WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?""",(cursor,highwater,limit)).fetchall()
        for seq,captured,raw,ih in rows:
            if captured>now:
                break
            p=json.loads(raw)
            if digest([seq,captured,p])!=ih:
                raise ValueError("input digest mismatch")
            if not p["issued"]<=captured<p["entry"]<p["due"]:
                raise ValueError("invalid registration chronology")
            cursor=seq
            dst.execute("INSERT OR REPLACE INTO execution_registration_anchor VALUES(1,?,?)",(seq,ih))
            counts["registration_scanned"]+=1
            if dst.execute("SELECT 1 FROM execution_registrations WHERE seq=?",(seq,)).fetchone():
                continue
            plan=p["plan"]
            if plan.get("source")!="capture" or p["sid"]!=0 or plan.get("position_at_decision")=="long":
                counts["unsupported"]+=1
                continue
            if now>=p["entry"]:
                counts["registration_late"]+=1
                continue
            quantity=number(plan["quantity"])
            fees={v:str(number(plan["fees"][v])) for v in VENUES}
            if quantity<=0 or any(not 0<=number(f)<10000 for f in fees.values()):
                raise ValueError("invalid quantity or configured fee")
            payload=dict(source_seq=seq,source_digest=ih,source_captured_at=captured,
                pair="BTC-USD",population="paper",quantity=str(quantity),
                configured_fee_bps=fees,fee_provenance="configured_paper_not_account",
                issued_at=p["issued"],entry_at=p["entry"],due_at=p["due"],scope=p["scope"])
            dst.execute("INSERT INTO execution_registrations VALUES(?,?,?,?,?,?)",
                (seq,now,p["entry"],p["due"],canonical(payload),digest([seq,now,payload])))
            for at in (p["entry"],p["due"]):
                for venue in VENUES:
                    dst.execute("""INSERT OR IGNORE INTO execution_pending_marks
                        SELECT ?,? WHERE NOT EXISTS(SELECT 1 FROM execution_book_marks
                        WHERE venue=? AND at=?)""",(at,venue,venue,at))
            counts["registered"]+=1
        dst.execute("INSERT OR REPLACE INTO execution_registration_cursor VALUES(1,?)",(cursor,))
        counts["registration_cursor"]=cursor
        counts["registration_highwater"]=highwater
        counts["registration_backlog"]=cursor<highwater
        # Shared immutable marks, bounded per tick. Missing marks are retried,
        # not converted to no-fill. Existing source marks lack arrival times.
        cursor=dst.execute("SELECT at,venue FROM execution_archive_cursor WHERE id=1").fetchone()
        cursor=cursor or (-1,"")
        clocks=dst.execute("""SELECT at,venue FROM execution_pending_marks
            WHERE (at,venue)>(?,?) AND at<=?
            ORDER BY at,venue LIMIT ?""",(cursor[0],cursor[1],now,limit)).fetchall()
        for at,venue in clocks:
            row=source.execute("SELECT book,volume FROM marks WHERE at=? AND venue=?",(at,venue)).fetchone()
            if row is None:
                counts["missing_marks"]+=1
                continue
            book=json.loads(row[0])
            payload=dict(venue=venue,at=at,observed_at=now,pair="BTC-USD",
                bids=book["bids"],asks=book["asks"],volume=row[1],
                provenance="retained_source_minute_mark",original_arrival_at=None,
                actual_fill=False)
            dst.execute("INSERT INTO execution_book_marks VALUES(?,?,?,?,?)",
                (venue,at,now,canonical(payload),digest([venue,at,now,payload])))
            dst.execute("DELETE FROM execution_pending_marks WHERE at=? AND venue=?",(at,venue))
            counts["marks_archived"]+=1
        next_cursor=clocks[-1] if len(clocks)==limit else (-1,"")
        dst.execute("INSERT OR REPLACE INTO execution_archive_cursor VALUES(1,?,?)",tuple(next_cursor))
    return dict(counts,mode="isolated_sampled_book_archive",
        training_eligible=False,promotion_eligible=False,actual_fills_verified=False)


def snapshot(dst,as_of):
    if dst.execute("PRAGMA query_only").fetchone()[0]!=1 or not dst.in_transaction:
        raise ValueError("requires query-only snapshot transaction")
    if type(as_of) is not int:
        raise ValueError("invalid snapshot clock")
    for seq,registered,entry,due,raw,ih in dst.execute(
        "SELECT * FROM execution_registrations WHERE registered_at<=? ORDER BY seq",(as_of,)):
        p=json.loads(raw)
        if digest([seq,registered,p])!=ih or not p["issued_at"]<=p["source_captured_at"]<=registered<entry<due or (entry,due)!=(p["entry_at"],p["due_at"]):
            raise ValueError("registration integrity failure")
        marks={}
        for venue in VENUES:
            for at in (entry,due):
                row=dst.execute("""SELECT observed_at,payload,digest FROM execution_book_marks
                    WHERE venue=? AND at=? AND observed_at<=?""",(venue,at,as_of)).fetchone()
                if row is None:
                    continue
                observed,raw,ih=row
                m=json.loads(raw)
                if digest([venue,at,observed,m])!=ih or observed<at or (m["venue"],m["at"],m["observed_at"])!=(venue,at,observed):
                    raise ValueError("mark integrity failure")
                marks[(venue,at)]=m
        yield dict(seq=seq,registered_at=registered,registration=p,marks=marks,
            complete=len(marks)==4,actual_fills_verified=False)
