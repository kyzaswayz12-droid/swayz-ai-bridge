"""Read-only independent research health snapshot; never grants activation."""
import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def report(db, now):
    if db.execute("PRAGMA query_only").fetchone()[0]!=1:
        raise ValueError("health diagnostics require query-only database")
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required={"fast_capture_state","fast_capture_log","intelligence_inputs",
              "intelligence_outcomes","intelligence_cycle","intelligence_publications",
              "intelligence_receipts","fast_capture_fault"}
    missing=sorted(required-tables)
    if missing:
        return dict(state="uninitialized_or_incompatible",missing_tables=missing,
                    promotion_eligible=False)
    latched=db.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
    capture=db.execute("""SELECT reason,count(*),min(lead_seconds),max(observed_at)
        FROM fast_capture_log WHERE observed_at<=? GROUP BY reason""",(now,)).fetchall()
    admissions={reason:dict(count=n,min_lead_seconds=lead,last_observed_at=at)
                for reason,n,lead,at in capture}
    accepted=admissions.get("captured",{}).get("count",0)
    attempted=sum(x["count"] for x in admissions.values())
    captured=db.execute("SELECT count(*) FROM intelligence_inputs WHERE observed_at<=?",(now,)).fetchone()[0]
    settled=db.execute("""SELECT count(*) FROM intelligence_outcomes o
        JOIN intelligence_inputs i USING(seq) WHERE o.observed_at<=? AND i.observed_at<=?""",(now,now)).fetchone()[0]
    oldest=db.execute("""SELECT min(json_extract(i.payload,'$.due')) FROM intelligence_inputs i
        LEFT JOIN intelligence_outcomes o ON o.seq=i.seq AND o.observed_at<=?
        WHERE i.observed_at<=? AND o.seq IS NULL""",(now,now)).fetchone()[0]
    cycle=db.execute("""SELECT observed_at,models_created FROM intelligence_cycle
        WHERE observed_at<=? ORDER BY day DESC LIMIT 1""",(now,)).fetchone()
    models=db.execute("SELECT count(*) FROM intelligence_publications WHERE published_at<=?",(now,)).fetchone()[0]
    receipt_count=db.execute("SELECT count(*) FROM intelligence_receipts WHERE observed_at<=?",(now,)).fetchone()[0]
    last_capture=max((x["last_observed_at"] for x in admissions.values()),default=None)
    return dict(state="research_ledger_snapshot",as_of=now,admissions=admissions,
        current_source_fault=latched[0] if latched else None,
        capture_settlement_training_blocked=bool(latched),
        attempted_supported=attempted,capture_fraction=accepted/attempted if attempted else None,
        captured=captured,settled=settled,pending=captured-settled,
        oldest_pending_due=oldest,oldest_pending_overdue_seconds=max(0,now-oldest) if oldest is not None else None,
        last_supported_observation_age_seconds=now-last_capture if last_capture is not None else None,
        last_training_cycle_at=cycle[0] if cycle else None,
        models_created_last_cycle=cycle[1] if cycle else None,published_models=models,
        prospective_receipts=receipt_count,
        database_allocated_bytes=db.execute("PRAGMA page_size").fetchone()[0]*db.execute("PRAGMA page_count").fetchone()[0],
        snapshot_training_limit_bytes=256*1024*1024,
        capture_log_reconciles=(accepted==captured),
        service_liveness_verified=False,host_resources_verified=False,
        promotion_eligible=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database",type=Path)
    args=p.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        print(json.dumps(report(db,int(time.time())),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
