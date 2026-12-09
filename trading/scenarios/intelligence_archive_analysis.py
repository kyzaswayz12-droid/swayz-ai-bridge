"""Read-only economic evaluation of archived, prospectively registered BTC marks.

Fixed base quantity; no assumed balance, budget, maker fill, or account fee.
Retained source marks certify sampled coverage, not continuous execution.
"""
import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from . import intelligence_execution_archive as archive
from . import intelligence_cross_venue_execution as cross
from .intelligence_fee_tiers import number


def evaluate(row,venue,as_of):
    p=row["registration"]
    q=number(p["quantity"])
    if q<=0 or p["pair"]!="BTC-USD" or p["population"]!="paper" or p["fee_provenance"]!="configured_paper_not_account":
        raise ValueError("invalid archived registration")
    marks=[]
    for at in (p["entry_at"],p["due_at"]):
        m=row["marks"].get((venue,at))
        if m is not None:
            if m["provenance"]!="retained_source_minute_mark" or m["actual_fill"] is not False:
                raise ValueError("invalid archive provenance")
            # Source marks passed the original collector coverage checks.
            # This does not assert full depth or current market freshness.
            m=dict(m,coverage_complete=True,evidence_ref=archive.digest(m))
        marks.append(m)
    buy,bs=cross.book(marks[0],venue,p["entry_at"],as_of,q,"asks")
    sell,ss=cross.book(marks[1],venue,p["due_at"],as_of,q,"bids")
    if buy is None or sell is None:
        return dict(state=bs if buy is None else ss,entry_state=bs,exit_state=ss)
    fee=number(p["configured_fee_bps"][venue])
    return cross.price_round_trip(buy,sell,q,fee,fee)


def report(db,as_of):
    groups={}
    for row in archive.snapshot(db,as_of):
        p=row["registration"]
        q=number(p["quantity"])
        key=(str(q.normalize()),p["due_at"]-p["entry_at"],
             str(number(p["configured_fee_bps"]["coinbase"]).normalize()),
             str(number(p["configured_fee_bps"]["kraken"]).normalize()))
        g=groups.setdefault(key,dict(registered=0,pending=0,complete_books=0,matched_priced=0,
            coinbase_only=0,kraken_only=0,neither=0,coinbase_better=0,kraken_better=0,ties=0,
            states={v:{} for v in archive.VENUES},
            sums={v:{k:number(0) for k in ("net_usd","cash_cost_usd","fee_cost_usd",
                "spread_cost_usd","depth_cost_usd","return_on_entry_cost_bps")} for v in archive.VENUES}))
        g["registered"]+=1
        if p["due_at"]>as_of:
            g["pending"]+=1
            continue
        g["complete_books"]+=int(row["complete"])
        results={v:evaluate(row,v,as_of) for v in archive.VENUES}
        for v,r in results.items():
            state=r["state"]
            g["states"][v][state]=g["states"][v].get(state,0)+1
        c,k=(results[v]["state"]=="priced" for v in archive.VENUES)
        if not (c and k):
            g["coinbase_only" if c else "kraken_only" if k else "neither"]+=1
            continue
        g["matched_priced"]+=1
        for v,r in results.items():
            for field in g["sums"][v]:
                g["sums"][v][field]+=number(r[field])
        a,b=(number(results[v]["net_usd"]) for v in archive.VENUES)
        g["coinbase_better" if a>b else "kraken_better" if b>a else "ties"]+=1
    output=[]
    for key,g in sorted(groups.items()):
        n=g["matched_priced"]
        sums=g.pop("sums")
        output.append(dict(quantity_btc=key[0],holding_seconds=key[1],
            configured_coinbase_fee_bps=key[2],configured_kraken_fee_bps=key[3],**g,
            means={v:{k:str(x/n) if n else None for k,x in sums[v].items()} for v in archive.VENUES},
            mean_coinbase_minus_kraken_net_usd=str((sums["coinbase"]["net_usd"]-sums["kraken"]["net_usd"])/n) if n else None))
    return dict(as_of=as_of,mode="prospective_archived_sampled_book_analysis",
        groups=output,fee_provenance="configured_paper_not_account",
        comparison_basis="equal BTC quantity, not equal committed capital",
        capital_affordability_verified=False,actual_fills_verified=False,
        original_book_arrival_verified=False,account_entitlement_verified=False,
        overlapping_windows_possible=True,portfolio_pnl=False,training_eligible=False,
        promotion_eligible=False)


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
