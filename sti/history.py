"""Historical research intake; no network, training or production writes.

Only pre-July 2026 development candles accepted. Prior historical validation,
final holdout and prospective experiments are excluded entirely.
OHLCVT volume is not executable liquidity; no simulated fill claims.
"""
import csv
import io
import math
from collections import Counter, deque, defaultdict
from datetime import datetime, timezone
from statistics import median, stdev
from .knowledge import canonical, digest, COMMIT, SHA

START=int(datetime(2018,1,1,tzinfo=timezone.utc).timestamp())
END=int(datetime(2026,7,1,tzinfo=timezone.utc).timestamp())
INTERVAL=3600
MAX_BYTES=8*1024*1024
MAX_ROWS=90000
PAIRS={"XBTUSD","ETHUSD"}
SOURCE="kraken_ohlcvt"

def inspect_csv(raw):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_BYTES:
        raise ValueError("Bounded CSV bytes required")
    rows=[]
    for row in csv.reader(io.StringIO(raw.decode("ascii"))):
        if len(row)!=7 or len(rows)>=MAX_ROWS:
            raise ValueError("Invalid OHLCVT row or row limit")
        at=int(row[0])
        o,h,l,c,v=map(float,row[1:6])
        n=int(row[6])
        if (not START<=at or at+INTERVAL>END or at%INTERVAL
                or not all(math.isfinite(x) for x in (o,h,l,c,v))
                or not 0<l<=min(o,c)<=max(o,c)<=h or v<=0 or n<=0
                or (rows and at<=rows[-1][0])):
            raise ValueError("Invalid candle, chronology or protected period")
        rows.append((at,o,h,l,c,v,n))
    if not rows:
        raise ValueError("Empty history")
    return rows

def coverage(rows):
    history=deque(maxlen=169)
    counts=Counter()
    days=defaultdict(set)
    joint=Counter()
    gaps=0
    missing_hours=0
    for row in rows:
        at,o,h,l,c,v,n=row
        if history and at-history[-1][0]!=INTERVAL:
            gaps+=1
            missing_hours+=(at-history[-1][0])//INTERVAL-1
            history.clear()
        if len(history)==169:
            # At candle open, classify solely from previously closed candles.
            prior=list(history)
            closes=[r[4] for r in prior]
            change=closes[-1]/closes[-25]-1
            returns=[math.log(b/a) for a,b in zip(closes,closes[1:])]
            recent=stdev(returns[-24:])
            baseline=stdev(returns[:-24])
            direction="rising" if change>=0.02 else "falling" if change<=-0.02 else "sideways"
            volatility="shock" if baseline>0 and recent>=2*baseline else "ordinary"
            base_volume=median(r[5] for r in prior[:-24])
            recent_volume=median(r[5] for r in prior[-24:])
            flow="low_volume_proxy" if recent_volume<0.5*base_volume else "ordinary_volume"
            for label in (direction,volatility,flow):
                counts[label]+=1
                days[label].add(at//86400)
            joint["|".join((direction,volatility,flow))]+=1
        history.append(row)
    return {"bars":len(rows),"first_open":rows[0][0],"last_close":rows[-1][0]+INTERVAL,
            "gap_events":gaps,"missing_hours":missing_hours,
            "classified_hours":sum(counts[k] for k in ("rising","falling","sideways")),
            "regime_hours":dict(counts),"regime_dates":{k:len(v) for k,v in days.items()},
            "joint_regime_hours":dict(joint),"liquidity_shortage_verified":False,
            "thresholds":{"trend_24h_fraction":0.02,"volatility_ratio":2,
                          "volume_ratio":0.5,"lookback_hours":169}}

def ingest(bank,raw,*,pair,expected_sha256,source_commit,created_at):
    if (pair not in PAIRS or not isinstance(expected_sha256,str)
            or not SHA.fullmatch(expected_sha256) or digest(raw)!=expected_sha256
            or not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit)
            or type(created_at) is not int):
        raise ValueError("Explicit source provenance required")
    rows=inspect_csv(raw)
    if created_at<rows[-1][0]+INTERVAL:
        raise ValueError("Evidence not yet closed")
    report=coverage(rows)
    metadata={"source":SOURCE,"pair":pair,"interval_seconds":INTERVAL,
              "raw_sha256":expected_sha256,"source_authenticity_verified":False,
              "historical_availability_assumed":True,"training_approved":False,
              "frozen_experiment":False,"development_only":True,"coverage":report}
    bank.db.execute("BEGIN IMMEDIATE")
    try:
        a=bank.put(raw)
        b=bank.put(canonical(report))
        key=bank.register(kind="market_evidence",source_commit=source_commit,
            created_at=created_at,parents=[],artifacts=[a,b],metadata=metadata)
        bank.db.execute("COMMIT")
    except BaseException:
        bank.db.execute("ROLLBACK")
        raise
    return {"record":key,"coverage":report,"training_approved":False,
            "execution_authorised":False}
