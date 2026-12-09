"""Unified read-only economics report for the prospective research ledger.

No settlement, training, account access or writes. Fee sensitivity is not
execution evidence. Missing prerequisites are reported instead of fabricated.
"""
import argparse
import json
import sqlite3
import time
from pathlib import Path
from contextlib import closing
from collections import defaultdict
from . import intelligence_health as health
from . import intelligence_risk_diagnostics as risk
from .intelligence_economics import rows
from .intelligence_fee_tiers import net_bps

FEE_CASES=(13,20,50,80)


def report(db,as_of):
    if type(as_of) is not int or db.execute("PRAGMA query_only").fetchone()[0]!=1:
        raise ValueError("requires query-only ledger and integer as-of")
    if not db.in_transaction:
        raise ValueError("requires consistent read transaction")
    h=health.report(db,as_of)
    result=dict(as_of=as_of,health=h,mode="read_only_economic_intelligence",
        training_eligible=False,promotion_eligible=False,portfolio_pnl=False,
        live_profitability_established=False)
    if h["state"]!="research_ledger_snapshot":
        return dict(result,state="incompatible_ledger")
    if h["current_source_fault"] or not h["capture_log_reconciles"]:
        return dict(result,state="blocked_integrity")
    orphan=db.execute("""SELECT count(*) FROM intelligence_outcomes o
        LEFT JOIN intelligence_inputs i USING(seq)
        WHERE o.observed_at<=? AND (i.seq IS NULL OR i.observed_at>?)""",(as_of,as_of)).fetchone()[0]
    if orphan:
        return dict(result,state="blocked_orphan_outcomes",orphan_outcomes=orphan)
    diagnostics=risk.report(db,as_of)
    cells=defaultdict(lambda:dict(settled=0,priced=0,attributed=0,cost_reversed=0,
        cases={str(f):dict(net_sum=0.,positive=0,recovered=0) for f in FEE_CASES}))
    # All settled rows, explicitly distinct from non-overlapping risk sample.
    for r in rows(db,as_of):
        if r["fee_provenance"]!="configured_paper_rate_not_verified_account_tier":
            raise ValueError("unexpected ledger fee provenance")
        for action,label in r["labels"].items():
            c=cells[(r["inputs"]["scope"],action,r["fee_bps"])]
            c["settled"]+=1
            net=label["net_bps"]
            if net is None:
                continue
            c["priced"]+=1
            gross=label["gross_bps"]
            if gross is None:
                continue
            c["attributed"]+=1
            c["cost_reversed"]+=int(gross>0 and net<0)
            for f in FEE_CASES:
                v=float(net_bps(gross,f,f))
                x=c["cases"][str(f)]
                x["net_sum"]+=v
                x["positive"]+=int(v>0)
                x["recovered"]+=int(net<0 and v>0)
    sensitivity=[]
    for key,c in sorted(cells.items()):
        for x in c["cases"].values():
            x["mean_net_bps"]=x.pop("net_sum")/c["attributed"] if c["attributed"] else None
        sensitivity.append(dict(scope=key[0],action=key[1],original_side_fee_bps=key[2],**c))
    return dict(result,state="descriptive_available" if h["settled"] else "awaiting_settlement",
        risk=diagnostics,fee_sensitivity=sensitivity,
        sensitivity_basis="same executable prices, hypothetical equal per-side fees, overlapping rows",
        evidence_gaps={
            "passive_execution":"explicit prospective order attempts, fills, terminal events and marks required",
            "dynamic_fee_frequency":"registered cash budgets and complete quantity/price/fee execution records required",
            "cross_venue":"matched raw book snapshots, fee observations and prefunded balance evidence required",
            "account_fees":"authenticated account fee observations required",
            "portfolio_risk":"capital commitments and executable liquidation marks required"},
        operational_integration_verified=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("database",type=Path)
    args=p.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        print(json.dumps(report(db,int(time.time())),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
