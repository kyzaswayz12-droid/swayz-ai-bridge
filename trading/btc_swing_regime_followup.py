"""Run a registered 2023 horizon curve, frozen regime check and wait-policy sensitivity."""
import argparse
import json
from pathlib import Path

import numpy as np

from .btc_style_research import HOUR, SIZE, read_candles
from .btc_swing_entry_placebo import BLOCK, BOOTSTRAPS, data_regimes, run
from .btc_swing_horizon_sweep import EARLY_DATES, dips, one_position, sweep
from .btc_swing_market_structure import read_bars
from .btc_swing_single_position import HOLD, LAG, iso, utc_day
from .pretraining import FINAL_TEST_FROM

WAIT = 24 * HOUR
LIMIT_VOL_MULTIPLIER = 0.5
PRICE_THROUGH = 0.0005
REGIME_DATES = tuple(f"{year}-{month:02d}-01" for year in range(2019,2023) for month in (1,4,7,10)) + ("2023-01-01",)


def reference_schedule(candles, boundaries):
    regimes = data_regimes(candles)
    output = {}
    for start, end in zip(boundaries, boundaries[1:]):
        a,b = map(utc_day,(start,end))
        entries = one_position(dips(candles,regimes,a,b,HOLD),candles,HOLD)
        output[start]={"end_exclusive":end,"policies":{"dip_rule":{"base":{"trades":[
            {"decision_utc":iso(t)} for t in entries
        ]}}}}
    return output


def read_batch(files):
    output = {}
    for file in files:
        rows = read_candles(file)
        if output.keys() & rows.keys():
            raise ValueError("Candle files overlap")
        output.update(rows)
    return output


def market_order(candles, at):
    return at, float(candles[at][0]), "market", 3


def wait_order(candles, bars, at, volatility, fallback):
    submit = at + LAG
    expires = submit + WAIT
    limit = float(candles[at-HOUR][1]) * (1 - LIMIT_VOL_MULTIPLIER * volatility)
    opening = float(candles[submit][0])
    if opening <= limit:
        # A limit that crosses at submission behaves as a taker and retains its actual cap.
        return submit, min(limit,opening*1.0003), "marketable_limit", 0
    for hour in range(submit,expires,HOUR):
        if bars[hour].low <= limit*(1-PRICE_THROUGH):
            return hour+HOUR, limit, "hypothetical_passive", 0
    return market_order(candles,expires) if fallback else (expires,None,"timeout_skip",0)


def payout(candles, order):
    at, entry, kind, entry_slip = order
    if entry is None:
        return {"end":at,"kind":kind,"net_bps":0.,"usd":0.}
    finish=at+HOLD
    buy=entry*(1+entry_slip/10_000)*1.001
    sell=float(candles[finish][0])*(1-0.0003)*0.999
    return {"end":finish,"kind":kind,"usd":(sell-buy)*float(SIZE),"net_bps":(sell/buy-1)*10_000,
            "drift_1h_bps":(float(candles[at+HOUR][0])/entry-1)*10_000,
            "drift_6h_bps":(float(candles[at+6*HOUR][0])/entry-1)*10_000}


def block_ci(blocks):
    rng=np.random.default_rng(4331)
    sum_bps=np.zeros(BOOTSTRAPS)
    n=np.zeros(BOOTSTRAPS)
    for group in blocks:
        values=np.asarray(group)
        idx=rng.integers(0,len(group),size=(BOOTSTRAPS,len(group)))
        sum_bps+=values[idx,0].sum(axis=1)
        n+=values[idx,1].sum(axis=1)
    return np.quantile(sum_bps[n>0]/n[n>0],[.05,.95]).tolist()


def wait_replay(candles,bars,reference):
    regimes=data_regimes(candles)
    report={}
    for start,fold in reference.items():
        a,b=map(utc_day,(start,fold["end_exclusive"]))
        if b>utc_day(FINAL_TEST_FROM.isoformat()):
            raise ValueError("Reserved final period")
        max_hold=HOLD+WAIT
        incomplete={(at-a)//BLOCK for at in range(a,b-LAG-max_hold,HOUR)
                    if at+LAG not in bars or at+LAG+max_hold not in candles}
        # A common complete path is required through all candidate fill and exit times.
        holes=[t for t in range(a,b,HOUR) if t not in candles or t not in bars]
        for missing in holes:
            incomplete.update((at-a)//BLOCK for at in range(max(a,missing-LAG-max_hold),missing+HOUR,HOUR)
                              if a<=at and at+LAG+max_hold<b)
        selected=[at for at in dips(candles,regimes,a,b,max_hold) if (at-a)//BLOCK not in incomplete]
        variants={"buy_now":[],"wait_then_skip":[],"wait_then_market":[]}
        for at in selected:
            sigma=regimes[at][1]
            variants["buy_now"].append((at,payout(candles,market_order(candles,at+LAG))))
            variants["wait_then_skip"].append((at,payout(candles,wait_order(candles,bars,at,sigma,False))))
            variants["wait_then_market"].append((at,payout(candles,wait_order(candles,bars,at,sigma,True))))
        report[start]={"end_exclusive":fold["end_exclusive"],"incomplete_blocks":sorted(incomplete),"signals":len(selected)}
        base=variants["buy_now"]
        for key,positions in variants.items():
            actual=[]
            pending=0
            for at,row in positions:
                if at>=pending:
                    actual.append(row)
                    pending=row["end"]
            outcomes=[row for _,row in positions]
            filled=[row for row in outcomes if row["kind"]!="timeout_skip"]
            passive=[row for row in filled if row["kind"]=="hypothetical_passive"]
            blocks={}
            for (at,item),(_,control) in zip(positions,base,strict=True):
                block=(at-a)//BLOCK
                tally=blocks.setdefault(block,[0.,0])
                tally[0]+=item["net_bps"]-control["net_bps"]
                tally[1]+=1
            report[start][key]={"standalone_net_bps_sum":sum(x["net_bps"] for x in outcomes),
                                "fills":len(filled),"passive_fills":len(passive),
                                "passive_drift_1h_bps_sum":sum(row["drift_1h_bps"] for row in passive),
                                "passive_drift_6h_bps_sum":sum(row["drift_6h_bps"] for row in passive),
                                "portfolio_net_usd":sum(row["usd"] for row in actual),
                                "portfolio_orders":len(actual),
                                "portfolio_trades":sum(row["kind"]!="timeout_skip" for row in actual),
                                "blocks":list(blocks.values())}
    total_signal=sum(f["signals"] for f in report.values())
    summary={}
    for key in ("buy_now","wait_then_skip","wait_then_market"):
        rows=[f[key] for f in report.values()]
        passive=sum(f["passive_fills"] for f in rows)
        summary[key]={"net_bps_per_signal":sum(f["standalone_net_bps_sum"] for f in rows)/total_signal,
                      "fills":sum(f["fills"] for f in rows),"passive_fills":passive,
                      "passive_mean_drift_1h_bps":sum(f["passive_drift_1h_bps_sum"] for f in rows)/passive if passive else None,
                      "passive_mean_drift_6h_bps":sum(f["passive_drift_6h_bps_sum"] for f in rows)/passive if passive else None,
                      "portfolio_trades":sum(f["portfolio_trades"] for f in rows),
                      "portfolio_net_usd":sum(f["portfolio_net_usd"] for f in rows),
                      "excess_vs_buy_90pct_bps":block_ci([f["blocks"] for f in rows if f["blocks"]])}
    return {"signals":total_signal,"summary":summary,"by_window":report}


def coverage(candles):
    return {"candles":len(candles),"missing_hours":(max(candles)-min(candles))//HOUR+1-len(candles),
            "start":iso(min(candles)),"last":iso(max(candles))}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles",type=Path,action="append",required=True)
    for name in ("early","regimes","reference","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    args=parser.parse_args()
    current=read_batch(args.candles)
    early=read_candles(args.early)
    regimes=read_candles(args.regimes)
    if max(early)>=utc_day("2024-01-01") or max(regimes)>=utc_day("2023-01-01"):
        parser.error("Historical files exceed their evaluation periods")
    reference=json.loads(args.reference.read_text(encoding="utf-8"))
    historic_schedule=reference_schedule(regimes,REGIME_DATES)
    historical=run(regimes,historic_schedule,{})
    annual={str(y):run(regimes,{d:f for d,f in historic_schedule.items() if d.startswith(str(y))},{})
            for y in range(2019,2023)}
    out={"2023_horizons":sweep(early,reference_schedule(early,EARLY_DATES)),
         "development_horizons":sweep(current,reference),
         "regime_combined":historical,"regime_annual":annual,
         "wait_policy":wait_replay(current,read_bars(args.candles),reference),
         "coverage":{"older_history":coverage(regimes),"2023_history":coverage(early)}}
    with args.output.open("x",encoding="utf-8") as stream:
        json.dump(out,stream,indent=2,allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
