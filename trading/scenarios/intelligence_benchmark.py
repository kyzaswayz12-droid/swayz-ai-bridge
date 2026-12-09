"""Synthetic end-to-end workload, never opens operational ledgers."""
import argparse
import json
import resource
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from . import intelligence_worker as worker
from . import intelligence_receipts as receipts

DAY=86400
MAX_SCOPES=20
MAX_ROWS_PER_DAY=50


def run(scopes=1, rows_per_day=5):
    if not 1<=scopes<=MAX_SCOPES or not 5<=rows_per_day<=MAX_ROWS_PER_DAY:
        raise ValueError("synthetic workload outside bounds")
    timings=dict(capture=0.,settlement=0.,train=0.,evaluation=0.)
    cpu_start=time.process_time()
    wall_start=time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="swayz-benchmark-") as tmp:
        root=Path(tmp)
        with closing(sqlite3.connect(root/"source.sqlite")) as src, closing(sqlite3.connect(root/"observer.sqlite")) as obs, closing(sqlite3.connect(root/"research.sqlite")) as dst:
            src.row_factory=obs.row_factory=sqlite3.Row
            src.execute("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
                issued INTEGER,entry INTEGER,due INTEGER,event TEXT,features TEXT,plan TEXT,
                prediction TEXT,candidate TEXT,incumbent TEXT)""")
            obs.execute("""CREATE TABLE trials(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
                issued INTEGER,entry INTEGER,due INTEGER,venue TEXT,quantity REAL,fee REAL,
                context TEXT,result TEXT)""")
            obs.execute("CREATE TABLE trade_lessons(seq INTEGER PRIMARY KEY,detail TEXT)")
            src.execute("PRAGMA query_only=ON")
            obs.execute("PRAGMA query_only=ON")
            worker.capture_tick(src,dst,clock=lambda:1,choices=True)
            seq=0
            plan=dict(source="stage",venue="coinbase",quantity=.001,fees={"coinbase":50},
                      actions={"policy":"enter","comparator":"sit_out"})
            for day in range(1,30):
                # Fixed synthetic clocks simulate observation over 29 UTC dates.
                # Model training after date 28, never backdate operational evidence.
                for slot in range(rows_per_day):
                    issued=day*DAY+slot*900
                    src.execute("PRAGMA query_only=OFF")
                    obs.execute("PRAGMA query_only=OFF")
                    for scope in range(scopes):
                        seq+=1
                        name="fixture-"+str(scope)
                        signal=slot%3
                        net=20. if signal else -20.
                        entry,due=issued+60,issued+660
                        features=json.dumps({"spread_bps":1.+signal,"buy_share":.4+.1*signal})
                        src.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (seq,41,name,issued,entry,due,str(seq),features,json.dumps(plan),"{}",None,None))
                        # Fixture outcome values are inserted only after capture below.
                    src.commit()
                    src.execute("PRAGMA query_only=ON")
                    start=time.perf_counter()
                    result=worker.capture_tick(src,dst,clock=lambda:issued+1,choices=True)
                    timings["capture"]+=time.perf_counter()-start
                    if result["captured"]!=scopes:
                        raise RuntimeError("fixture capture incomplete")
                    for index in range(seq-scopes+1,seq+1):
                        row=src.execute("SELECT * FROM decisions WHERE seq=?",(index,)).fetchone()
                        gain=net if slot%5 else None
                        def lesson(value):
                            return {"evidence":{"entry":"filled" if value is not None else "insufficient_depth","exit":"filled"},"net_bps":value}
                        delayed=net-2. if gain is not None else None
                        outcome={"learned_at":due+1,"net_bps":{"enter":gain,"delay":delayed}}
                        obs.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (index,41,row["scope"],issued,entry,due,"coinbase",.001,50,
                             json.dumps({"original_event":str(index)}),json.dumps(outcome)))
                        obs.execute("INSERT INTO trade_lessons VALUES(?,?)",
                            (index,json.dumps({"enter":lesson(gain),"delay":lesson(delayed)})))
                    obs.commit()
                    obs.execute("PRAGMA query_only=ON")
                    start=time.perf_counter()
                    result=worker.settlement_tick(src,obs,dst,clock=lambda:due+2)
                    timings["settlement"]+=time.perf_counter()-start
                    if result["settled"]!=scopes:
                        raise RuntimeError("fixture settlement incomplete")
                if day==28:
                    start=time.perf_counter()
                    trained=worker.train_tick(dst,clock=lambda:29*DAY-1,snapshot_dir=root)
                    timings["train"]+=time.perf_counter()-start
                    if trained["state"]!="completed" or trained["created"]!=scopes:
                        raise RuntimeError("fixture training incomplete")
            now=30*DAY
            start=time.perf_counter()
            status=worker.status(dst,now)
            choices=receipts.report(dst,now)
            evaluations=worker.registry.review(dst,now)
            timings["evaluation"]+=time.perf_counter()-start
            model_receipts=dst.execute("""SELECT count(*) FROM intelligence_receipts
                WHERE json_extract(payload,'$.model_id') IS NOT NULL""").fetchone()[0]
            db_bytes=dst.execute("PRAGMA page_size").fetchone()[0]*dst.execute("PRAGMA page_count").fetchone()[0]
    # Linux ru_maxrss is KiB; macOS reports bytes.
    peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(mode="synthetic_only",scopes=scopes,rows_per_day=rows_per_day,
                rows=seq,timing_seconds=timings,wall_seconds=time.perf_counter()-wall_start,
                cpu_seconds=time.process_time()-cpu_start,
                process_peak_rss_bytes=peak*(1 if sys.platform=="darwin" else 1024),
                database_bytes=db_bytes,capture_rows_per_second=seq/max(timings["capture"],1e-9),
                settlement_rows_per_second=seq/max(timings["settlement"],1e-9),
                status=status,choices=choices,model_receipts=model_receipts,
                evaluated_models=len(evaluations),promotion_eligible=False)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scopes",type=int,default=1)
    parser.add_argument("--rows-per-day",type=int,default=5)
    args=parser.parse_args()
    print(json.dumps(run(args.scopes,args.rows_per_day),allow_nan=False,indent=2))


if __name__=="__main__":
    main()
