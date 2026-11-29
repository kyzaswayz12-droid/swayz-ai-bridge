"""Frozen dip-rule horizon sweep with a shared, multiplicity-aware placebo."""
import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import mean, median

import numpy as np

from .btc_style_research import HOUR, SIZE, read_candles
from .btc_swing_entry_placebo import BLOCK, BOOTSTRAPS, DRAWS, cost, data_regimes, run
from .btc_swing_single_position import HOLD, LAG, iso, utc_day
from .pretraining import FINAL_TEST_FROM

HORIZONS = (6, 12, 24, 48, 72, 120, 168)
EARLY_DATES = ("2023-01-01", "2023-04-01", "2023-07-01", "2023-10-01", "2024-01-01")


def dips(candles, regimes, a, b, hold):
    for at, (trending, _, _) in regimes.items():
        if a <= at and at + LAG + hold < b and trending:
            recent = candles[at-HOUR][1]
            if recent < candles[at-25*HOUR][1]:
                yield at


def one_position(schedules, candles, hold):
    pending = 0
    selected = []
    for at in schedules:
        end = at + LAG + hold
        if at < pending or at+LAG not in candles or end not in candles:
            continue
        selected.append(at)
        pending = end
    return selected


def early_replay(candles):
    regimes = data_regimes(candles)
    reference = {}
    for start,end in zip(EARLY_DATES, EARLY_DATES[1:]):
        a,b = map(utc_day, (start,end))
        entries = one_position(dips(candles,regimes,a,b,HOLD),candles,HOLD)
        reference[start] = {"end_exclusive":end, "policies":{"dip_rule":{"base":{"trades":[
            {"decision_utc":iso(t)} for t in entries
        ]}}}}
    return run(candles, reference, {})


def payoff(candles, at, horizon, fee=0, slippage=0):
    opening = float(candles[at + LAG][0])
    closing = float(candles[at + LAG + horizon*HOUR][0])
    return cost(opening,closing,fee,slippage)[1]


def match_fold(candles, regimes, a, b):
    maximum = max(HORIZONS)*HOUR
    allowed = range(a,b-LAG-maximum,HOUR)
    blocked = {(at-a)//BLOCK for at in allowed if at+LAG not in candles
               or any(at+LAG+hours*HOUR not in candles for hours in HORIZONS)}
    volatility = median(regime[1] for at,regime in regimes.items() if at < a)
    pool = defaultdict(list)
    real = defaultdict(list)
    for at in allowed:
        block = (at-a)//BLOCK
        if at not in regimes or block in blocked:
            continue
        upward, vol, weekend = regimes[at]
        if not upward:
            continue
        key = (block,vol>=volatility,weekend)
        pool[key].append(at)
        if candles[at-HOUR][1] < candles[at-25*HOUR][1]:
            real[key].append(at)
    return pool,real,sorted(blocked)


def percentile_thresholds(observed, placebo):
    centered = placebo - placebo.mean(axis=0)
    maxima = centered.max(axis=1)
    return {
        "critical_max_90pct_excess_bps": float(np.quantile(maxima,.90)),
        "adjusted_upper_tail_fraction": [(1+int((maxima>=value).sum()))/(len(maxima)+1) for value in observed],
        "centered_placebo_max_bps": maxima.tolist(),
    }


def pooled_intervals(groups, rng, observed):
    deltas = np.zeros((BOOTSTRAPS,len(HORIZONS)))
    counts = np.zeros(BOOTSTRAPS)
    for blocks in groups:
        indexes = rng.integers(0,len(blocks),size=(BOOTSTRAPS,len(blocks)))
        differences = np.asarray([d for d,_ in blocks])
        weights = np.asarray([n for _,n in blocks])
        deltas += differences[indexes].sum(axis=1)
        counts += weights[indexes].sum(axis=1)
    valid = counts>0
    samples = deltas[valid]/counts[valid,None]
    uncertainty = samples.std(axis=0)
    standardized = np.divide(samples-observed, uncertainty, out=np.zeros_like(samples), where=uncertainty>0)
    z = np.quantile(np.abs(standardized).max(axis=1),.90)
    intervals = np.stack((observed-z*uncertainty,observed+z*uncertainty),axis=1)
    hours = np.asarray(HORIZONS, dtype=float)
    centered = hours - hours.mean()
    weights = centered / np.square(centered).sum()
    slope = float(observed @ weights)
    fitted = observed.mean() + slope * centered
    variance = np.square(observed - observed.mean()).sum()
    r_squared = float(1 - np.square(observed - fitted).sum() / variance) if variance else 0.0
    bounds = np.quantile(samples @ weights, [.05, .95]).tolist()
    line = {"slope_bps_per_hour": slope, "slope_90pct_interval": bounds, "r_squared": r_squared,
            "consistent_with_protocol": slope > 0 and bounds[0] > 0 and r_squared >= .80}
    return np.quantile(samples,[.05,.95],axis=0).T.tolist(), intervals.tolist(), line


def sweep(candles, reference):
    regimes=data_regimes(candles)
    rng=np.random.default_rng(21639)
    actual=np.zeros(len(HORIZONS))
    null=np.zeros((DRAWS,len(HORIZONS)))
    uniform_null=np.zeros_like(null)
    total_n=0
    block_groups=[]
    windows={}
    cumulative=np.zeros(len(HORIZONS))
    samples=0
    for start,fold in reference.items():
        a,b=map(utc_day,(start,fold["end_exclusive"]))
        if b > utc_day(FINAL_TEST_FROM.isoformat()):
            raise ValueError("Final period remains reserved")
        pool,real,blocked=match_fold(candles,regimes,a,b)
        observed=np.zeros(len(HORIZONS))
        placebo=np.zeros((DRAWS,len(HORIZONS)))
        uniform=np.zeros_like(placebo)
        counts=defaultdict(int)
        differences=defaultdict(lambda:np.zeros(len(HORIZONS)))
        rotation={block:rng.random(DRAWS) for block in sorted({key[0] for key in real})}
        picked=sorted(at for values in real.values() for at in values)
        for key,times in real.items():
            if not times:
                continue
            matrix=np.asarray([[payoff(candles,at,h) for h in HORIZONS] for at in pool[key]])
            outcomes=np.asarray([[payoff(candles,at,h) for h in HORIZONS] for at in times]).sum(axis=0)
            count=len(times)
            # Single matched index draw preserves the across-horizon dependence for the max test.
            draws=np.vstack([rng.choice(len(matrix),size=count,replace=False) for _ in range(DRAWS)])
            uniform+=matrix[draws].sum(axis=1)
            locations={at:i for i,at in enumerate(pool[key])}
            original_indexes=np.asarray([locations[at] for at in times])
            shift=(rotation[key[0]]*len(matrix)).astype(int)
            clustered=(original_indexes[None,:]+shift[:,None])%len(matrix)
            samples_by_horizon=matrix[clustered].sum(axis=1)
            observed+=outcomes
            placebo+=samples_by_horizon
            differences[key[0]]+=outcomes-samples_by_horizon.mean(axis=0)
            counts[key[0]]+=count
        if not picked:
            continue
        feasible={}
        for hours in HORIZONS:
            locked=one_position(picked,candles,hours*HOUR)
            values=[payoff(candles,at,hours,10,3) for at in locked]
            dollars=[cost(float(candles[at+LAG][0]),float(candles[at+LAG+hours*HOUR][0]),10,3)[0]
                     for at in locked]
            open_hour = next(t for t in range(a,b,HOUR) if t in candles)
            close_hour = next(t for t in range(b-HOUR,a-HOUR,-HOUR) if t in candles)
            exposure = len(locked)*hours*HOUR/(close_hour-open_hour)
            exposure_benchmark = exposure * float(SIZE*(candles[close_hour][0]-candles[open_hour][0]))
            feasible[str(hours)]={"trades":len(locked),"net_bps_per_trade":mean(values) if values else None,
                                  "net_usd":sum(dollars),"exposure_fraction":exposure,
                                  "exposure_matched_hold_usd":exposure_benchmark,
                                  "after_cost_excess_over_exposure_usd":sum(dollars)-exposure_benchmark}
        # Choose using preceding folds only. Subtracting the same 26 bps for all horizons preserves ranking.
        choice=HORIZONS[int(cumulative.argmax())] if samples else None
        n=len(picked)
        excess=observed-placebo.mean(axis=0)
        windows[start]={"signals":n,"excluded_blocks":blocked,"gross_bps":(observed/n).tolist(),
                        "excess_bps":(excess/n).tolist(),"feasible":feasible,"chosen_on_prior_folds":choice}
        cumulative+=excess
        samples+=n
        total_n+=n
        actual+=observed
        null+=placebo
        uniform_null+=uniform
        block_groups.append([(difference,counts[k]) for k,difference in sorted(differences.items())])
    gross=actual/total_n
    null/=total_n
    uniform_null/=total_n
    excess=gross-null.mean(axis=0)
    intervals, simultaneous, line=pooled_intervals(block_groups,rng,excess)
    return {"matched_signals":total_n,"windows":windows,"horizons":[
        {"hours":h,"gross_bps":float(gross[i]),"placebo_bps":float(null[:,i].mean()),"excess_bps":float(excess[i]),
         "excess_bps_per_hour":float(excess[i]/h),"excess_minus_26bps":float(excess[i]-26),
         "block_excess_interval_90pct_bps":intervals[i],
         "simultaneous_block_90pct_bps":simultaneous[i]}
        for i,h in enumerate(HORIZONS)
    ],"max_test":percentile_thresholds(excess,null),"linear_shape_test":line,
       "uniform_match_sensitivity":percentile_thresholds(gross-uniform_null.mean(axis=0),uniform_null)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles",type=Path,action="append",required=True)
    for name in ("early","reference","fill-audit","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    args=parser.parse_args()
    candles={}
    for file in args.candles:
        rows=read_candles(file)
        if rows.keys() & candles.keys():
            parser.error("Candle files overlap")
        candles.update(rows)
    early=read_candles(args.early)
    if max(early)>=utc_day(EARLY_DATES[-1]) or early.keys() & candles.keys():
        parser.error("Extra coverage must end before the original January 2024 history")
    reference=json.loads(args.reference.read_text())
    coverage=json.loads(args.fill_audit.read_text())["strategies"]["dip_rule"]["quote_coverage"]
    results={"with_all_priced_trades":run(candles,reference,coverage,complete_blocks=False),
             "pre_2024_frozen_72h":early_replay(early),"horizon_sweep":sweep(candles,reference),
             "pre_2024_candles":len(early)}
    with args.output.open("x",encoding="utf-8") as stream:
        json.dump(results,stream,indent=2,allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
