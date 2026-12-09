"""Independent economics archive trial acceptance against upstream captured inputs.

No automatic activation, settlement, training, or model promotion. Assess
prospective registration and retention of source marks available at evaluation.
"""
import argparse
import json
import time
from contextlib import closing
from pathlib import Path
from . import intelligence_execution_archive as archive
from . import intelligence_economics_worker as worker

MIN_SECONDS=86400
MIN_OPPORTUNITIES=100
MIN_REGISTRATION=.95
MIN_AVAILABLE_MARKS=.95


def assess(research,source,dst,started,ended,initial_cursor):
    if not all(type(t) is int for t in (started,ended,initial_cursor)) or not 0<=started<ended or initial_cursor<0:
        raise ValueError("invalid trial boundary")
    if any(db.execute("PRAGMA query_only").fetchone()[0]!=1 or not db.in_transaction for db in (research,source,dst)):
        raise ValueError("requires read-only snapshot transactions")
    eligible={}
    registered_population={}
    for seq,at,raw,ih in research.execute("SELECT seq,observed_at,payload,digest FROM intelligence_inputs WHERE seq>? AND observed_at>=? AND observed_at<=? ORDER BY seq",(initial_cursor,started,ended)):
        p=json.loads(raw)
        if archive.digest([seq,at,p])!=ih or not p["issued"]<=at<p["entry"]<p["due"]:
            raise ValueError("source evidence integrity failure")
        plan=p["plan"]
        if p["sid"]==0 and plan.get("source")=="capture" and plan.get("position_at_decision")!="long":
            registered_population[seq]=(at,p,ih)
            if p["entry"]<=ended:
                eligible[seq]=(at,p,ih)
    verified=mismatches=orphan=0
    required=set()
    stored={}
    for row in archive.snapshot(dst,ended):
        seq=row["seq"]
        p=row["registration"]
        if row["registered_at"]<started:
            orphan+=1
            continue
        if seq not in registered_population:
            orphan+=1
            continue
        at,original,ih=registered_population[seq]
        if (p["source_digest"]!=ih or p["source_captured_at"]!=at or p["source_seq"]!=seq
            or p["scope"]!=original["scope"] or p["issued_at"]!=original["issued"]
            or p["entry_at"]!=original["entry"] or p["due_at"]!=original["due"]
            or archive.number(p["quantity"])!=archive.number(original["plan"]["quantity"])
            or p["configured_fee_bps"]!={v:str(archive.number(original["plan"]["fees"][v])) for v in archive.VENUES}
            or p["pair"]!="BTC-USD" or p["population"]!="paper" or p["fee_provenance"]!="configured_paper_not_account"):
            mismatches+=1
            continue
        if seq not in eligible:
            continue
        verified+=1
        for t in (p["entry_at"],p["due_at"]):
            if t<=ended:
                required.update((v,t) for v in archive.VENUES)
        stored.update(row["marks"])
    available=retained=unavailable=0
    for v,t in required:
        original=source.execute("SELECT book,volume FROM marks WHERE at=? AND venue=?",(t,v)).fetchone()
        m=stored.get((v,t))
        if original is None:
            unavailable+=1
            continue
        available+=1
        b=json.loads(original[0])
        if m is not None:
            if m["bids"]!=b["bids"] or m["asks"]!=b["asks"] or m["volume"]!=original[1]:
                mismatches+=1
            else:
                retained+=1
    upstream_fault=bool(research.execute("SELECT 1 FROM fast_capture_fault WHERE id=1").fetchone())
    fraction=verified/len(eligible) if eligible else None
    mark_fraction=retained/available if available else None
    enough=ended-started>=MIN_SECONDS and len(eligible)>=MIN_OPPORTUNITIES and available>=MIN_OPPORTUNITIES
    blocked=upstream_fault or mismatches or orphan
    passed=enough and fraction>=MIN_REGISTRATION and mark_fraction>=MIN_AVAILABLE_MARKS
    return dict(state="blocked" if blocked else "insufficient_observations" if not enough else "archive_criteria_met" if passed else "archive_criteria_not_met",
        started=started,ended=ended,initial_cursor=initial_cursor,eligible=len(eligible),
        verified_registrations=verified,registration_fraction=fraction,required_unique_marks=len(required),
        available_source_marks=available,verified_retained_marks=retained,available_mark_fraction=mark_fraction,
        source_marks_unavailable_at_review=unavailable,mismatches=mismatches,orphan_registrations=orphan,
        upstream_fault=upstream_fault,activation_authorized=False,promotion_eligible=False,
        host_capacity_verified=False,service_liveness_verified=False,
        source_mark_completeness_verified=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ended",type=int,required=True)
    a=p.parse_args()
    if a.ended>int(time.time()):
        p.error("assessment boundary cannot be in the future")
    with closing(worker.readonly(worker.RESEARCH)) as r, closing(worker.readonly(worker.SOURCE)) as s, closing(worker.readonly(worker.STATE/"archive.sqlite")) as d:
        trial=d.execute("SELECT revision,started,initial_cursor FROM execution_trial WHERE id=1").fetchone()
        if trial is None:
            raise ValueError("missing immutable trial boundary")
        result=assess(r,s,d,trial[1],a.ended,trial[2])
        result["revision"]=trial[0]
    result["worker_fault_present"]=any((worker.STATE/n).exists() for n in ("FAULT","IN_FLIGHT"))
    if result["worker_fault_present"]:
        result["state"]="blocked"
    print(json.dumps(result,allow_nan=False,indent=2))


if __name__=="__main__":
    main()
