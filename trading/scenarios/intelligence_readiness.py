"""Read-only timing readiness audit. No historical training evidence is created."""
import argparse
import json
import sqlite3
from pathlib import Path
from contextlib import closing
from collections import defaultdict


def study(db, start, as_of, intervals=(15,30,60,300,900)):
    """Estimate capture feasibility under ideal polling with unknown phase.

    Uniform phase is a sensitivity assumption, not observed capture performance.
    Ignores publication lag, transaction visibility, inference and processing time.
    """
    if start>=as_of or any(type(x) is not int or x<=0 for x in intervals):
        raise ValueError("invalid timing audit parameters")
    groups=defaultdict(lambda:dict(n=0,invalid=0,min_window_seconds=None,
                                   ideal_phase_capture_sum={str(x):0. for x in intervals}))
    for sid,issued,entry,due,raw in db.execute(
        """SELECT sid,issued,entry,due,plan FROM decisions
        WHERE issued>=? AND issued<? ORDER BY issued,seq""",(start,as_of)):
        plan=json.loads(raw)
        actions=plan.get("actions",{})
        if plan.get("source") not in ("capture","stage") or "enter" not in actions.values():
            continue
        venue=plan.get("venue") or (plan.get("policy") if actions.get("policy")=="enter" else plan.get("comparator"))
        if venue not in ("coinbase","kraken") or plan.get("position_at_decision")=="long":
            continue
        cell=groups[str(sid)]
        if not issued<entry<due:
            cell["invalid"]+=1
            continue
        window=entry-issued
        cell["n"]+=1
        old=cell["min_window_seconds"]
        cell["min_window_seconds"]=window if old is None else min(old,window)
        for interval in intervals:
            cell["ideal_phase_capture_sum"][str(interval)]+=min(1.,window/interval)
    for cell in groups.values():
        sums=cell.pop("ideal_phase_capture_sum")
        cell["ideal_phase_capture_fraction"]={k:v/cell["n"] if cell["n"] else None for k,v in sums.items()}
    return dict(start=start,as_of=as_of,groups=dict(groups),
                mode="ideal_poll_phase_sensitivity_not_measured_capture",
                training_eligible=False,promotion_eligible=False)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("--start",type=int,required=True)
    parser.add_argument("--as-of",type=int,required=True)
    args=parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        print(json.dumps(study(db,args.start,args.as_of),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
