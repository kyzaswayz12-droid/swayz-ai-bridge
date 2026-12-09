"""Read-only capture acceptance assessment against source decisions, not just admissions.

Proposed engineering thresholds, not promotion policy or activation authority.
Both databases must be opened read-only. Use the recorded initial source cursor
from the supervised arm invocation; never infer it from captured rows.
"""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from .intelligence_fast_capture import supported
from .intelligence_evidence import canonical

MIN_SECONDS=86400
MIN_SUPPORTED=100
MIN_FRACTION=.95


def assess(source, research, initial_cursor, started, ended):
    if any(db.execute("PRAGMA query_only").fetchone()[0]!=1 for db in (source,research)):
        raise ValueError("both ledgers must be query-only")
    if type(initial_cursor) is not int or initial_cursor<0 or not 0<=started<ended:
        raise ValueError("invalid trial boundary")
    source.row_factory=sqlite3.Row
    research.row_factory=sqlite3.Row
    total=captured=missing=late=mismatch=0
    # Count all supported source decisions whose entry deadline has passed,
    # including rows the worker never scanned. Exclude pre-arm history.
    for row in source.execute("""SELECT * FROM decisions WHERE seq>? AND issued>=?
        AND issued<entry AND entry<due AND entry<=? ORDER BY seq""",
        (initial_cursor,started,ended)):
        if not supported(row):
            continue
        total+=1
        log=research.execute("SELECT * FROM fast_capture_log WHERE seq=?",(row["seq"],)).fetchone()
        record=research.execute("SELECT * FROM intelligence_inputs WHERE seq=?",(row["seq"],)).fetchone()
        if log is None or log["observed_at"]>ended:
            missing+=1
            if record is not None and record["observed_at"]<=ended:
                mismatch+=1
            continue
        if log["reason"]!="captured":
            late+=1
            if record is not None:
                mismatch+=1
            continue
        if record is None or record["observed_at"]!=log["observed_at"] or not started<=record["observed_at"]<row["entry"]:
            mismatch+=1
            continue
        payload={k:row[k] for k in ("sid","scope","issued","entry","due","event")}
        payload.update({k:json.loads(row[k]) for k in ("features","plan","prediction")})
        payload.update(candidate=row["candidate"],incumbent=row["incumbent"])
        digest=hashlib.sha256(canonical([row["seq"],record["observed_at"],payload]).encode()).hexdigest()
        if canonical(payload)!=record["payload"] or digest!=record["digest"] or record["observed_at"]<row["issued"]:
            mismatch+=1
            continue
        captured+=1
    orphaned=research.execute("""SELECT count(*) FROM intelligence_inputs i
        LEFT JOIN fast_capture_log l ON l.seq=i.seq
        WHERE i.observed_at<=? AND (l.seq IS NULL OR l.reason!='captured' OR l.observed_at!=i.observed_at)""",(ended,)).fetchone()[0]
    fault=research.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
    activity={table:research.execute("SELECT count(*) FROM "+table).fetchone()[0]
              for table in ("intelligence_outcomes","intelligence_models","intelligence_receipts","intelligence_cycle","intelligence_publications")}
    fraction=captured/total if total else None
    blockers=[]
    if fault: blockers.append("source_continuity_fault")
    if mismatch or orphaned: blockers.append("evidence_mismatch")
    if any(activity.values()): blockers.append("non_capture_activity_present")
    enough=ended-started>=MIN_SECONDS and total>=MIN_SUPPORTED
    state="blocked" if blockers else "insufficient_observations" if not enough else "capture_criteria_met" if fraction>=MIN_FRACTION else "capture_criteria_not_met"
    return dict(state=state,started=started,ended=ended,initial_cursor=initial_cursor,
        eligible_source_decisions=total,verified_captures=captured,missing_admissions=missing,
        late_admissions=late,mismatches=mismatch,orphaned_or_inconsistent_inputs=orphaned,capture_fraction=fraction,blockers=blockers,
        non_capture_activity=activity,host_capacity_verified=False,service_liveness_verified=False,
        activation_authorized=False,promotion_eligible=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("research",type=Path)
    p.add_argument("--initial-cursor",type=int,required=True)
    p.add_argument("--started",type=int,required=True)
    p.add_argument("--ended",type=int,required=True)
    a=p.parse_args()
    if a.source.samefile(a.research):
        p.error("distinct ledgers required")
    with closing(sqlite3.connect(a.source.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as src, closing(sqlite3.connect(a.research.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as dst:
        for db in (src,dst):
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
        print(json.dumps(assess(src,dst,a.initial_cursor,a.started,a.ended),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
