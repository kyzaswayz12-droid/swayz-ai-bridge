"""Import settled paper decisions from an operator-provided offline SQLite snapshot.

No connection to the running learner, no source writes, no exchange or model calls.
A snapshot must be made consistently by a separately authorised operator.
"""
import argparse
import json
import math
import os
import sqlite3
import stat
from pathlib import Path
from contextlib import closing
from .knowledge import KnowledgeBank, canonical, digest, COMMIT, MAX_BYTES

AFTER_HOLDOUT=1796083200
MAX_ROWS=1000
MAX_SNAPSHOT_BYTES=2**30
QUERY="""SELECT d.seq,d.scope,d.event,d.sid,d.issued,d.entry,d.due,d.features,
 d.plan,d.incumbent,d.candidate,d.prediction,o.learned_at,o.status,o.detail,o.policy,o.control
 FROM decisions d JOIN outcomes o ON o.seq=d.seq
 WHERE d.seq>? AND o.learned_at<=? ORDER BY d.seq LIMIT ?"""

def finite(value):
    return type(value) in (int,float) and math.isfinite(value)

def parse(value,kind):
    result=json.loads(value,parse_constant=lambda x: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    if not isinstance(result,kind):
        raise ValueError("Unexpected JSON structure")
    return result

def normalize(row,cutoff):
    d=dict(row)
    if (any(type(d[k]) is not int for k in ("seq","sid","issued","entry","due","learned_at"))
            or d["seq"]<=0 or not 1<=d["sid"]<=100
            or not AFTER_HOLDOUT<=d["issued"]<d["entry"]<d["due"]<=d["learned_at"]<=cutoff
            or not isinstance(d["event"],str) or not d["event"]
            or d["status"] not in ("complete","incomplete","activity")):
        raise ValueError("Invalid paper evidence chronology or identity")
    for k in ("features","plan","prediction","detail"):
        d[k]=parse(d[k],dict)
    d["scope"]=parse(d["scope"],list)
    if (not d["features"] or not all(finite(v) for v in d["features"].values())
            or not d["scope"] or d["scope"][0]!=d["sid"]
            or d["scope"][-1]!=sorted(d["features"])):
        raise ValueError("Invalid decision feature schema")
    for k in ("known_at","regime_known"):
        if k in d["plan"] and (type(d["plan"][k]) is not int or d["plan"][k]>d["issued"]):
            raise ValueError("Future information in decision plan")
    if d["status"]=="complete":
        if not all(finite(d[k]) for k in ("policy","control")):
            raise ValueError("Invalid settled return")
    # Incomplete/activity rows remain evidence, never eligible training labels.
    d["training_label_available"]=d["status"]=="complete"
    return d

def snapshot_bytes(path):
    with path.open("rb") as f:
        import hashlib
        h=hashlib.sha256()
        total=0
        for chunk in iter(lambda:f.read(1024*1024),b""):
            total+=len(chunk)
            if total>MAX_SNAPSHOT_BYTES:
                raise ValueError("Snapshot exceeds limit")
            h.update(chunk)
    return h.hexdigest()

def import_batch(bank,snapshot,*,source_commit,cutoff,after_seq=0,limit=MAX_ROWS):
    path=Path(snapshot)
    if (not path.is_absolute() or path.resolve()!=path or path.name!="learner-snapshot.sqlite3"
            or not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit)
            or type(cutoff) is not int or cutoff<AFTER_HOLDOUT
            or type(after_seq) is not int or after_seq<0 or type(limit) is not int or not 1<=limit<=MAX_ROWS):
        raise ValueError("Explicit snapshot and bounded import required")
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o222 or st.st_size>MAX_SNAPSHOT_BYTES:
        raise PermissionError("Sealed read-only snapshot required")
    if path.parent==bank.root or any(p.exists() or p.is_symlink() for p in
            (Path(str(path)+"-wal"),Path(str(path)+"-shm"),Path(str(path)+"-journal"))):
        raise PermissionError("Standalone snapshot without SQLite sidecars required")
    sha=snapshot_bytes(path)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True,timeout=1)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for table in ("decisions","outcomes"):
            if db.execute("SELECT type FROM sqlite_schema WHERE name=?",(table,)).fetchone()[0]!="table":
                raise ValueError("Expected source table")
        rows=[]
        for row in db.execute(QUERY,(after_seq,cutoff,limit)):
            rows.append(normalize(row,cutoff))
            if len(canonical(rows[-1]))>256*1024:
                raise ValueError("Oversized source record")
    if snapshot_bytes(path)!=sha or path.stat()!=st:
        raise ValueError("Source changed during import")
    if not rows:
        return {"imported":0,"next_after_seq":after_seq,"snapshot_sha256":sha,
                "execution_authorised":False}
    payload=canonical({"version":1,"source":"learner_paper_ledger","rows":rows})
    if len(payload)>MAX_BYTES:
        raise ValueError("Batch too large; reduce limit")
    metadata={"source":"learner_paper_ledger","snapshot_sha256":sha,"cutoff":cutoff,
        "first_seq":rows[0]["seq"],"last_seq":rows[-1]["seq"],"rows":len(rows),
        "complete":sum(r["training_label_available"] for r in rows),
        "source_commit_verified":False,"point_in_time_validated":False,
        "training_approved":False,"frozen_experiment":True}
    bank.db.execute("BEGIN IMMEDIATE")
    try:
        artifact=bank.put(payload)
        key=bank.register(kind="market_evidence",source_commit=source_commit,created_at=cutoff,
                          parents=[],artifacts=[artifact],metadata=metadata)
        bank.db.execute("COMMIT")
    except BaseException:
        bank.db.execute("ROLLBACK")
        raise
    return {"imported":len(rows),"next_after_seq":rows[-1]["seq"],"snapshot_sha256":sha,
            "record":key,"training_approved":False,"execution_authorised":False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot",type=Path,required=True)
    parser.add_argument("--research-root",type=Path,required=True)
    parser.add_argument("--source-commit",required=True)
    parser.add_argument("--cutoff",type=int,required=True)
    parser.add_argument("--after-seq",type=int,default=0)
    parser.add_argument("--limit",type=int,default=MAX_ROWS)
    args=parser.parse_args()
    with closing(KnowledgeBank(args.research_root)) as bank:
        print(json.dumps(import_batch(bank,args.snapshot,source_commit=args.source_commit,
            cutoff=args.cutoff,after_seq=args.after_seq,limit=args.limit),sort_keys=True))

if __name__=="__main__":
    main()
