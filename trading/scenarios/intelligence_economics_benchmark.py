"""Bounded synthetic economics performance benchmark; no operational paths.

Measures the actual archive, analysis, manifest and passive-print adapter code.
Fixture clocks and coverage declarations are synthetic, not trading evidence.
"""
import argparse
import csv
import gzip
import json
import resource
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from . import intelligence_evidence as evidence
from . import intelligence_execution_archive as archive
from . import intelligence_archive_analysis as analysis
from . import intelligence_coverage_manifest as manifests
from . import intelligence_collector_print_adapter as adapter
from trading.live_market_capture import BOOK_FIELDS, TRADE_FIELDS

DAY=86400
US=1000000


def run(days=2,slots=120,sizes=3,prints_per_segment=2000):
    if not all(type(x) is int for x in (days,slots,sizes,prints_per_segment)):
        raise ValueError("integer workload required")
    if not 1<=days<=30 or not 1<=slots<=1440 or not 1<=sizes<=10 or days*slots*sizes>50000 or not 1<=prints_per_segment<=50000:
        raise ValueError("synthetic workload outside bounds")
    wall=time.perf_counter()
    cpu=time.process_time()
    timing={}
    ticks=[]
    counts=dict(registered=0,marks_archived=0)
    storage=[]
    daily=[]
    with tempfile.TemporaryDirectory(prefix="swayz-economics-benchmark-") as tmp:
        root=Path(tmp)
        with closing(sqlite3.connect(root/"research.sqlite")) as r, closing(sqlite3.connect(root/"market.sqlite")) as s, closing(sqlite3.connect(root/"archive.sqlite")) as d:
            evidence.setup(r)
            s.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL,PRIMARY KEY(at,venue))")
            book=json.dumps(dict(bids=[[str(50000-i*10),"1"] for i in range(10)],
                                 asks=[[str(50010+i*10),"1"] for i in range(10)]))
            seq=0
            def tick(now):
                start=time.perf_counter()
                result=archive.tick(r,s,d,now)
                ticks.append(time.perf_counter()-start)
                for k in counts:
                    counts[k]+=result[k]
            start=time.perf_counter()
            for day in range(days):
                day_start=time.perf_counter()
                day_cpu=time.process_time()
                tick_start=len(ticks)
                for slot in range(slots):
                    issued=(day+1)*DAY+slot*60
                    entry,due=issued+10,issued+50
                    r.execute("PRAGMA query_only=OFF")
                    s.execute("PRAGMA query_only=OFF")
                    for size in range(sizes):
                        seq+=1
                        evidence.append(r,"intelligence_inputs",seq,issued+1,
                            dict(sid=0,scope="fixture-"+str(size),issued=issued,entry=entry,due=due,
                                 plan=dict(source="capture",quantity=str((size+1)/1000),
                                    fees={"coinbase":50,"kraken":80})))
                    r.commit()
                    r.execute("PRAGMA query_only=ON")
                    for at in (entry,due):
                        for venue in archive.VENUES:
                            s.execute("INSERT INTO marks VALUES(?,?,?,?)",(at,venue,book,1.0))
                    s.commit()
                    s.execute("PRAGMA query_only=ON")
                    tick(issued+2)
                    tick(due+1)
                storage.append(d.execute("PRAGMA page_size").fetchone()[0]*d.execute("PRAGMA page_count").fetchone()[0])
                day_ticks=sorted(ticks[tick_start:])
                daily.append(dict(day=day+1,registrations_total=seq,allocated_bytes=storage[-1],
                    archive_tick_count=len(day_ticks),archive_tick_total_seconds=sum(day_ticks),
                    archive_tick_p95_seconds=day_ticks[(95*len(day_ticks)+99)//100-1],
                    archive_tick_max_seconds=max(day_ticks),
                    wall_seconds=time.perf_counter()-day_start,cpu_seconds=time.process_time()-day_cpu))
            timing["archive_with_fixture_ingestion"]=time.perf_counter()-start
            timing["archive_ticks"]=sum(ticks)
            if counts!={"registered":seq,"marks_archived":days*slots*4}:
                raise RuntimeError("archive benchmark incomplete")
            d.execute("PRAGMA query_only=ON")
            d.execute("BEGIN")
            start=time.perf_counter()
            report=analysis.report(d,(days+2)*DAY)
            timing["matched_analysis"]=time.perf_counter()-start
            matched=sum(g["matched_priced"] for g in report["groups"])
            if matched!=seq:
                raise RuntimeError("analysis benchmark incomplete")
        start=time.perf_counter()
        def segment(venue,t,idx):
            symbol="BTC-USD" if venue=="coinbase" else "XBT-USD"
            stem=f"{venue}-{t}-abcdef12-{idx}"
            with gzip.open(root/(stem+".book.csv.gz"),"wt",newline="") as f:
                w=csv.writer(f);w.writerow(BOOK_FIELDS)
                w.writerows([(venue,symbol,t,t,"true","bid",49990,1),
                             (venue,symbol,t,t,"true","ask",50010,1)])
            with gzip.open(root/(stem+".trades.csv.gz"),"wt",newline="") as f:
                w=csv.writer(f);w.writerow(TRADE_FIELDS)
                for i in range(prints_per_segment):
                    at=t+1+i
                    w.writerow((venue,symbol,at,at,idx*prints_per_segment+i,50000,"0.001","sell"))
            return stem+".trades.csv.gz"
        raw_bytes=0
        manifests_out=[]
        for venue in archive.VENUES:
            a=segment(venue,100*US,1)
            b=segment(venue,400*US,2)
            raw_bytes+=sum(p.stat().st_size for p in root.glob(venue+"-*.csv.gz"))
            manifests_out.append((venue,a,b))
        timing["raw_fixture_generation"]=time.perf_counter()-start
        start=time.perf_counter()
        candidates=[]
        for venue,a,b in manifests_out:
            m=manifests.candidate(root,a,b,dict(venue=venue,session=a.removesuffix(".trades.csv.gz"),
                reason="rotation",book_rows=2,trade_rows=prints_per_segment),701*US)
            if m["complete"]:
                raise RuntimeError("candidate must not assert coverage")
            candidates.append(m)
        timing["manifest_validation"]=time.perf_counter()-start
        start=time.perf_counter()
        for m in candidates:
            # Only this synthetic fixture has intentionally complete trade coverage.
            synthetic_manifest=dict(m,complete=True,coverage_evidence_ref="synthetic-fixture")
            result=adapter.evaluate(root,dict(venue=m["venue"],pair="BTC-USD",population="paper",
                side="buy",registered_us=99*US,arrival_us=100*US,deadline_us=400*US,
                quantity="1",limit_price="50000",evidence_ref="synthetic-fixture"),
                [synthetic_manifest],702*US)
            if result["state"]!="descriptive_trade_print_sensitivity" or result["simulated_fill_quantity"] is not None:
                raise RuntimeError("passive fixture incomplete")
        timing["passive_adapter"]=time.perf_counter()-start
    growth=(storage[-1]-storage[0])/(days-1) if days>1 else storage[-1]
    ordered=sorted(ticks)
    rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(mode="synthetic_economics_only",days=days,slots_per_day=slots,sizes=sizes,
        registrations=seq,matched=matched,marks=counts["marks_archived"],archive_tick_count=len(ticks),
        archive_tick_max_seconds=max(ticks),archive_tick_p95_seconds=ordered[(95*len(ordered)+99)//100-1],
        timings_seconds=timing,wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu,
        peak_process_rss_bytes=rss*(1 if sys.platform=="darwin" else 1024),
        archive_allocated_bytes=storage[-1],archive_daily_allocated_bytes=storage,
        daily_performance=daily,
        last_day_to_first_day_p95_ratio=daily[-1]["archive_tick_p95_seconds"]/max(daily[0]["archive_tick_p95_seconds"],1e-9),
        estimated_fixture_daily_growth_bytes=growth,
        estimated_fixture_30day_bytes=storage[0]+29*growth,
        estimated_fixture_90day_bytes=storage[0]+89*growth,
        raw_fixture_compressed_bytes=raw_bytes,raw_prints_processed=2*prints_per_segment,
        raw_prints_per_second=2*prints_per_segment/max(timing["passive_adapter"],1e-9),
        host_capacity_verified=False,raw_retention_projection_included=False,
        training_eligible=False,promotion_eligible=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days",type=int,default=2)
    p.add_argument("--slots",type=int,default=120)
    p.add_argument("--sizes",type=int,default=3)
    p.add_argument("--prints-per-segment",type=int,default=2000)
    a=p.parse_args()
    print(json.dumps(run(a.days,a.slots,a.sizes,a.prints_per_segment),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
