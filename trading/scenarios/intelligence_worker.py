"""Independent research orchestration. No installation or trading authority.

Capture and settlement use short transactions. Expensive fitting runs on a
bounded disk-backed snapshot, then publishes immutable artifacts in a
short transaction. A single training process is assumed; competing publishes
fail closed. This prototype requires resource benchmarking before activation.
"""
import argparse
import json
import sqlite3
import time
import tempfile
import shutil
from contextlib import closing
from pathlib import Path
from . import intelligence_fast_capture as capture
from . import intelligence_fast_settlement as settlement
from . import intelligence_receipts as receipts
from . import intelligence_cycle as cycle
from . import intelligence_registry as registry
from . import intelligence_evidence as evidence

DAY=86400
MAX_SNAPSHOT_BYTES=256*1024*1024
MIN_FREE_BYTES=512*1024*1024
MAX_SNAPSHOT_SECONDS=30


def setup(dst):
    capture.setup(dst)
    cycle.setup(dst)
    receipts.setup(dst)
    dst.execute('CREATE TABLE IF NOT EXISTS intelligence_publications(model_id TEXT PRIMARY KEY,published_at INTEGER NOT NULL)')
    for action in ("UPDATE","DELETE"):
        dst.execute(f"""CREATE TRIGGER IF NOT EXISTS intelligence_publications_{action.lower()}_guard
            BEFORE {action} ON intelligence_publications BEGIN
            SELECT RAISE(ABORT,'append-only publication'); END""")
    dst.execute("""CREATE TRIGGER IF NOT EXISTS intelligence_publications_insert_guard
        BEFORE INSERT ON intelligence_publications WHEN EXISTS(
        SELECT 1 FROM intelligence_publications WHERE model_id=NEW.model_id)
        OR NOT EXISTS(SELECT 1 FROM intelligence_models WHERE model_id=NEW.model_id
                      AND cutoff<=NEW.published_at)
        BEGIN SELECT RAISE(ABORT,'invalid or duplicate publication'); END""")
    dst.commit()


def capture_tick(source,dst,clock=time.time,limit=1000,choices=False):
    setup(dst)
    return capture.tick(source,dst,clock,limit,
                        on_capture=(lambda db,seq,clock: receipts.record(db,seq,clock,require_publication=True)) if choices else None)


def settlement_tick(source,observer,dst,clock=time.time,limit=1000):
    return settlement.tick(source,observer,dst,clock,limit)


def train_tick(dst,clock=time.time,snapshot_dir=None):
    """Snapshot outside write transaction; use real publication time for eligibility."""
    if dst.in_transaction:
        raise ValueError("training requires a connection without an open transaction")
    setup(dst)
    latched=dst.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
    if latched:
        return dict(state="source_fault",fault=latched[0],created=0)
    started=int(clock())
    day=started//DAY
    previous=dst.execute("SELECT max(day) FROM intelligence_cycle").fetchone()[0]
    if previous is not None and day<=previous:
        return dict(state="already_attempted",created=0)
    page_size=dst.execute("PRAGMA page_size").fetchone()[0]
    size=page_size*dst.execute("PRAGMA page_count").fetchone()[0]
    if size>MAX_SNAPSHOT_BYTES:
        return dict(state="snapshot_size_limit",created=0,snapshot_bytes=size)
    if shutil.disk_usage(snapshot_dir or tempfile.gettempdir()).free<MIN_FREE_BYTES+size:
        return dict(state="snapshot_disk_limit",created=0)
    deadline=time.monotonic()+MAX_SNAPSHOT_SECONDS
    def progress(status,remaining,total):
        if total*page_size>MAX_SNAPSHOT_BYTES or time.monotonic()>deadline:
            raise RuntimeError("snapshot resource limit")
    with tempfile.TemporaryDirectory(prefix="swayz-intelligence-",dir=snapshot_dir) as tmp:
        with closing(sqlite3.connect(Path(tmp)/"fit.sqlite")) as copy:
            dst.backup(copy,pages=128,progress=progress,sleep=.01)
            with copy:
                created=registry.refit(copy,started)
            artifacts=[registry.load(copy.execute(
                "SELECT artifact FROM intelligence_models WHERE model_id=?",(identity,)).fetchone()[0])
                for identity in created]
    published=int(clock())
    if published<started or published//DAY!=day:
        return dict(state="publication_clock_changed",created=0)
    # Preserve the training cutoff, but require actual publication before use.
    # A separate append-only table supplies this clock to the receipt selector.
    with dst:
        dst.execute("BEGIN IMMEDIATE")
        latched=dst.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
        if latched:
            return dict(state="source_fault",fault=latched[0],created=0)
        last=dst.execute("SELECT max(day) FROM intelligence_cycle").fetchone()[0]
        if last is not None and day<=last:
            return dict(state="already_attempted",created=0)
        published=int(clock())
        if published<started or published//DAY!=day:
            return dict(state="publication_clock_changed",created=0)
        for model in artifacts:
            dst.execute("INSERT INTO intelligence_models VALUES(?,?,?,?)",
                (model["model_id"],model["scope"],model["cutoff"],evidence.canonical(model)))
            dst.execute("INSERT INTO intelligence_publications VALUES(?,?)",
                        (model["model_id"],published))
        dst.execute("INSERT INTO intelligence_cycle VALUES(?,?,?)",(day,published,len(artifacts)))
    return dict(state="completed",created=len(artifacts),published_at=published)


def status(dst,now):
    counts=evidence.counts(dst,now)
    captured=dst.execute("SELECT count(*) FROM intelligence_inputs WHERE observed_at<=?",(now,)).fetchone()[0]
    settled=sum(counts["enter"].values())
    models=dst.execute("SELECT count(*) FROM intelligence_publications WHERE published_at<=?",(now,)).fetchone()[0]
    return dict(captured=captured,settled=settled,pending=captured-settled,
                outcomes=counts,published_models=models,promotion_eligible=False)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("capture","settle","train","status"))
    parser.add_argument("destination",type=Path)
    parser.add_argument("--source",type=Path)
    parser.add_argument("--observer",type=Path)
    parser.add_argument("--choices",action="store_true")
    parser.add_argument("--snapshot-dir",type=Path)
    args=parser.parse_args()
    dest=args.destination.resolve()
    paths=[p.resolve() for p in (args.source,args.observer) if p is not None]
    if any(p==dest or (p.exists() and dest.exists() and p.samefile(dest)) for p in paths):
        parser.error("destination must be distinct from sources")
    # Never open an unrelated existing database for mutation.
    if not dest.exists() and args.mode!="capture":
        parser.error("capture must initialize the destination")
    with closing(sqlite3.connect(dest,timeout=2)) as dst:
        tables={r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables and "fast_capture_state" not in tables:
            parser.error("destination is not a fast-capture research database")
        if args.mode=="capture":
            if not args.source:
                parser.error("capture requires source")
            with closing(readonly(args.source)) as src:
                result=capture_tick(src,dst,choices=args.choices)
        elif args.mode=="settle":
            if not args.source or not args.observer:
                parser.error("settlement requires both sources")
            with closing(readonly(args.source)) as src, closing(readonly(args.observer)) as obs:
                result=settlement_tick(src,obs,dst)
        elif args.mode=="train":
            result=train_tick(dst,snapshot_dir=args.snapshot_dir)
        else:
            dst.execute("PRAGMA query_only=ON")
            result=status(dst,int(time.time()))
        print(json.dumps(result,allow_nan=False))


def readonly(path):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


if __name__=="__main__":
    main()
