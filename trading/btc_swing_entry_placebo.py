"""Audit frozen dip entries against matched schedules and a cost ladder."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from random import Random
from statistics import mean, median

import numpy as np

from .btc_style_research import HOUR, SIZE, read_candles
from .btc_swing_single_position import HOLD, LAG, utc_day
from .pretraining import FINAL_TEST_FROM

BLOCK = 14 * 24 * HOUR
DRAWS = 2000
BOOTSTRAPS = 5000
STAGING = (("zero_cost", 0, 0), ("fees_only", 10, 0), ("fees_and_slippage", 10, 3),
           ("double_cost", 20, 6))
MAKER_SENSITIVITY = (0, 5, 10, 15, 20, 25)


def data_regimes(candles):
    result = {}
    for at in sorted(candles):
        latest = at - HOUR
        first = latest - 168 * HOUR
        if any(t not in candles for t in range(first, latest + HOUR, HOUR)):
            continue
        closes = [float(candles[t][1]) for t in range(latest - 24 * HOUR, latest + HOUR, HOUR)]
        volatility = sum((right / left - 1)**2 for left, right in zip(closes, closes[1:]))**0.5
        result[at] = (candles[latest][1] > candles[first][1], volatility,
                      datetime.fromtimestamp(at, timezone.utc).weekday() >= 5)
    return result


def cost(entry, exit_, fee_bps, slip_bps):
    buy = entry * (1 + slip_bps / 10_000)
    sell = exit_ * (1 - slip_bps / 10_000)
    net = sell * (1 - fee_bps / 10_000) - buy * (1 + fee_bps / 10_000)
    return net * float(SIZE), net / (buy * (1 + fee_bps / 10_000)) * 10_000


def sample_schedule(initial, groups, pools, draws, rng):
    """Gibbs draws on fixed strata with non-overlapping positions."""
    current = list(initial)
    for sweep in range(250 + draws * 6):
        for i in rng.sample(range(len(current)), len(current)):
            old = current[i]
            other = sorted(at for j, at in enumerate(current) if j != i)
            def permitted(at):
                pos = bisect_left(other, at)
                return ((pos == 0 or at - other[pos - 1] >= LAG + HOLD)
                        and (pos == len(other) or other[pos] - at >= LAG + HOLD))
            # A uniform proposal that fails the spacing constraint leaves the state unchanged.
            replacement = rng.choice(pools[groups[i]])
            current[i] = replacement if permitted(replacement) else old
        if sweep >= 250 and (sweep - 250) % 6 == 0:
            yield tuple(current)


def fold_data(candles, regimes, reference, *, complete_blocks=True):
    combined = {}
    excluded = []
    for start, fold in reference.items():
        a,b = map(utc_day, (start, fold["end_exclusive"]))
        if b > utc_day(FINAL_TEST_FROM.isoformat()):
            raise ValueError("Final-test windows remain reserved")
        vol = median(v[1] for at,v in regimes.items() if at < a)
        candidates = {at: ((at-a)//BLOCK, regime[1] >= vol, regime[2])
                      for at,regime in regimes.items() if a <= at and at + LAG + HOLD < b and regime[0]}
        # Use a common externally observed block coverage mask, never a candidate's price outcome.
        incomplete = {(at-a)//BLOCK for at in range(a,b-LAG-HOLD,HOUR)
                      if at+LAG not in candles or at+LAG+HOLD not in candles} if complete_blocks else set()
        original = [int(datetime.fromisoformat(trade["decision_utc"]).timestamp())
                    for trade in fold["policies"]["dip_rule"]["base"]["trades"]]
        kept = [at for at in original if (at-a)//BLOCK not in incomplete]
        excluded.extend(at for at in original if (at-a)//BLOCK in incomplete)
        strata = [candidates[at] for at in kept]
        pools = defaultdict(list)
        for at, group in candidates.items():
            if group[0] not in incomplete and at+LAG in candles and at+LAG+HOLD in candles:
                pools[group].append(at)
        if any(b-a < LAG+HOLD for a,b in zip(kept,kept[1:])):
            raise ValueError("Original schedule overlaps")
        combined[start] = {"trades": kept, "strata": strata, "pools": pools,
                           "excluded_blocks": sorted(incomplete), "full_schedule": original}
    return combined, excluded


def block_interval(per_fold):
    rng = np.random.default_rng(28759)
    values = []
    for _ in range(BOOTSTRAPS):
        excess, count = 0.0, 0
        for blocks in per_fold:
            for i in rng.integers(0,len(blocks),size=len(blocks)):
                excess += blocks[i][0]
                count += blocks[i][1]
        if count:
            values.append(excess/count)
    return np.quantile(values, [0.05,0.95]).tolist()


def run(candles, reference, fill_coverage, *, complete_blocks=True):
    regimes = data_regimes(candles)
    folds, excluded = fold_data(candles, regimes, reference, complete_blocks=complete_blocks)

    @lru_cache(maxsize=None)
    def prices(at):
        return tuple(float(candles[t][0]) for t in (at+LAG,at+LAG+HOLD))

    @lru_cache(maxsize=None)
    def gross(at):
        return cost(*prices(at),0,0)[1]

    full = [at for fold in folds.values() for at in fold["full_schedule"]]
    observed = [at for fold in folds.values() for at in fold["trades"]]
    if not observed:
        raise ValueError("No complete blocks match the original policy")
    from_draws = [0.0] * DRAWS
    per_fold = []
    report = {}
    for index,(start,fold) in enumerate(folds.items()):
        trades,strata,pools = (fold[k] for k in ("trades","strata","pools"))
        if not trades:
            continue
        blocks = sorted({key[0] for key in strata})
        original_pnl = {block:sum(gross(at) for at,group in zip(trades,strata,strict=True) if group[0]==block)
                        for block in blocks}
        obs_count = Counter(key[0] for key in strata)
        null_pnl = Counter()
        draw_totals = []
        unique = set()
        for chain in range(4):
            random = Random(8133 + index*4 + chain)
            scheduled = sample_schedule(trades,strata,pools,DRAWS//4,random)
            for i,draw in enumerate(scheduled,chain*(DRAWS//4)):
                unique.add(tuple(sorted(draw)))
                total = 0.0
                for at,group in zip(draw,strata,strict=True):
                    outcome = gross(at)
                    null_pnl[group[0]] += outcome
                    total += outcome
                from_draws[i] += total
                draw_totals.append(total/len(trades))
        per_fold.append([(original_pnl[b]-null_pnl[b]/DRAWS,obs_count[b]) for b in blocks])
        report[start] = {"matched_trades":len(trades),"excluded_blocks":fold["excluded_blocks"],
                         "gross_actual_bps_per_trade": sum(map(gross,trades))/len(trades),
                         "gross_placebo_bps_per_trade": mean(draw_totals),
                         "placebo_unique_schedules":len(unique),
                         "placebo_eligible_hours":sum(map(len,pools.values()))}
    actual = mean(map(gross,observed))
    null = [total/len(observed) for total in from_draws]
    ladder = {}
    for name,fee,slip in (*STAGING, *((f"maker_fee_{fee}bps_conditional",fee,0) for fee in MAKER_SENSITIVITY)):
        vals = [cost(*prices(at),fee,slip) for at in full]
        ladder[name] = {"usd":sum(x[0] for x in vals), "bps_per_trade":mean(x[1] for x in vals)}
    before = [prices(at) for at in full]
    break_even = 10_000 * sum(y-x for x,y in before) / sum(x+y for x,y in before)
    average_gross = ladder["zero_cost"]["bps_per_trade"] / 10_000
    mean_return_break_even = 10_000 * average_gross / (2 + average_gross)
    return {
        "scope": {"block_days":14,"draws":DRAWS,"bootstrap_draws":BOOTSTRAPS,"full_trades":len(full),
                  "matched_trades":len(observed),"excluded_dates":excluded,"random_seed":8133},
        "gross": {"observed_bps_per_trade":actual,"placebo_average_bps":mean(null),
                  "placebo_central_90pct_bps":np.quantile(null,[.05,.95]).tolist(),
                  "observed_percentile":sum(value<=actual for value in null)/DRAWS,
                  "excess_bps":actual-mean(null),"block_bootstrap_excess_90pct_bps":block_interval(per_fold)},
        "windows":report,"cost_ladder":ladder, "break_even_all_in_per_side_bps":break_even,
        "break_even_mean_return_per_side_bps":mean_return_break_even,
        "passive": {"status":"unverified_passive_fill_and_queue",
                    "aggressive_quote_audit_only":fill_coverage,
                    "maker_sensitivity_requires_full_fills_at_candle_prices":True},
        "placebo_means_bps":null,
    }


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles",type=Path,action="append",required=True)
    for name in ("reference","fill-audit","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    args=parser.parse_args()
    candles={}
    for file in args.candles:
        batch=read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    prior=json.loads(args.reference.read_text())
    brackets=json.loads(args.fill_audit.read_text())["strategies"]["dip_rule"]["quote_coverage"]
    result=run(candles,prior,brackets)
    with args.output.open("x",encoding="utf-8") as stream:
        json.dump(result,stream,indent=2,allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
