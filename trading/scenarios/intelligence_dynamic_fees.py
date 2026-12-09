"""Hypothetical dynamic Kraken standard spot USD fee replay.

Only previously observed, unexpired fills can qualify. A same-second batch
cannot qualify itself. Optional recognition lag is a scenario, not a claim
about exchange tier refresh. Never uses actual account volume or submits orders.
"""
from .intelligence_fee_tiers import number, kraken_volume_case
from .intelligence_turnover import WINDOW
from .intelligence_execution_comparison import outcome, ARMS
from collections import defaultdict
from copy import deepcopy


def replay(opportunities, as_of, initial_cash, arm, max_attempts_per_day,
           min_spacing_seconds=0, recognition_lag_seconds=0):
    if arm not in ARMS or type(as_of) is not int:
        raise ValueError("invalid configuration")
    if type(max_attempts_per_day) is not int or max_attempts_per_day<1:
        raise ValueError("invalid frequency")
    if any(type(x) is not int or x<0 for x in (min_spacing_seconds,recognition_lag_seconds)):
        raise ValueError("invalid delay")
    initial=number(initial_cash)
    if initial<=0:
        raise ValueError("invalid cash")
    cash=initial
    pending=None
    history=[]
    fee_log=[]
    decisions=[]
    day_attempts=defaultdict(int)
    counts=dict(admitted=0,overlap=0,frequency_limit=0,spacing_limit=0,
        capital_limit=0,closed=0,confirmed_no_fill=0,unresolved=0)
    total_fees=number(0)
    total_recorded_fees=number(0)
    total_turnover=number(0)
    peak=initial
    drawdown=number(0)
    seen=set()
    scope=None
    last=None

    def release(until):
        nonlocal cash,pending,total_fees,total_recorded_fees,total_turnover,peak,drawdown
        if pending is None:
            return
        o=pending
        r=o.get("alternatives",{}).get(arm)
        if r is None or o["due_at"]>until or r["observed_at"]>until:
            return
        original=outcome(o,arm,r,until)
        if original["net_bps"] is None:
            return
        changed=deepcopy(r)
        trial_history=list(history)
        trial_log=[]
        recorded=number(0)
        simulated=number(0)
        turnover=number(0)
        for f in sorted(changed["fills"],key=lambda x:(x["at"],x["fill_id"])):
            at=f["at"]
            eligible=sum((v for t,k,v in trial_history
                if at-WINDOW<t<at and k+recognition_lag_seconds<at),number(0))
            tier=kraken_volume_case(eligible)
            rate=number(tier[f["liquidity"]+"_bps"])
            value=number(f["quantity"])*number(f["price"])
            old=number(f["fee_quote"])
            fee=value*rate/10000
            f["fee_quote"]=str(fee)
            trial_history.append((at,f["observed_at"],value))
            trial_log.append(dict(opportunity_id=o["opportunity_id"],fill_id=f["fill_id"],
                executed_at=at,prior_eligible_usd=str(eligible),tier_usd=tier["threshold_usd"],
                fee_bps=str(rate),fee_usd=str(fee),recorded_fee_usd=str(old)))
            recorded+=old
            simulated+=fee
            turnover+=value
        # Repricing can make an originally affordable order unaffordable.
        # Do not invent resized fills or use the future to avoid admission.
        try:
            result=outcome(o,arm,changed,until)
        except ValueError as exc:
            if str(exc)!="capital budget exceeded":
                raise
            return
        if result["net_bps"] is None:
            return
        budget=number(o["budget_quote"])
        cash+=budget*(1+result["net_bps"]/10000)
        history.extend(trial_history[len(history):])
        fee_log.extend(trial_log)
        total_fees+=simulated
        total_recorded_fees+=recorded
        total_turnover+=turnover
        counts[result["state"]]+=1
        peak=max(peak,cash)
        drawdown=max(drawdown,(peak-cash)/peak)
        pending=None

    for o in sorted(opportunities,key=lambda x:(x["observed_at"],x["opportunity_id"])):
        decision,known,entry,delay,deadline,due=(o[k] for k in
            ("decision_at","observed_at","entry_at","delayed_entry_at","passive_deadline_at","due_at"))
        if not all(type(t) is int for t in (decision,known,entry,delay,deadline,due)) or not decision<=known<entry<delay<due or not entry<=deadline<due:
            raise ValueError("invalid clocks")
        if known>as_of:
            continue
        key=tuple(o[k] for k in ("venue","pair","population","quote_currency"))
        if key[0]!="kraken" or key[2] not in ("synthetic","paper") or key[3]!="USD" or not o.get("evidence_ref") or o.get("standard_spot_eligible") is not True:
            raise ValueError("requires eligible hypothetical Kraken USD spot evidence")
        if scope is None:
            scope=key
        if key!=scope:
            raise ValueError("mixed scope")
        oid=o["opportunity_id"]
        if not oid or oid in seen:
            raise ValueError("duplicate opportunity")
        seen.add(oid)
        budget=number(o["budget_quote"])
        if budget<=0:
            raise ValueError("invalid budget")
        release(known)
        if pending is not None:
            reason="overlap"
        elif day_attempts[known//86400]>=max_attempts_per_day:
            reason="frequency_limit"
        elif last is not None and known-last<min_spacing_seconds:
            reason="spacing_limit"
        elif cash<budget:
            reason="capital_limit"
        else:
            reason="admitted"
            cash-=budget
            pending=o
            day_attempts[known//86400]+=1
            last=known
        counts[reason]+=1
        decisions.append(dict(opportunity_id=oid,reason=reason))
    release(as_of)
    counts["unresolved"]=int(pending is not None)
    rolling=sum((v for t,k,v in history if as_of-WINDOW<t<=as_of and k+recognition_lag_seconds<=as_of),number(0))
    return dict(mode="hypothetical_dynamic_spot_fee_replay",scope=scope,arm=arm,
        recognition_lag_seconds=recognition_lag_seconds,counts=counts,decisions=decisions,
        available_cash=str(cash),reserved_budget=str(number(pending["budget_quote"]) if pending else number(0)),
        final_equity=str(cash) if pending is None else None,
        net_return_bps=str((cash/initial-1)*10000) if pending is None else None,
        settled_drawdown_pct=str(drawdown*100),settled_turnover_usd=str(total_turnover),
        simulated_fees_usd=str(total_fees),recorded_fees_same_fills_usd=str(total_recorded_fees),
        rolling_recognized_settled_volume_usd=str(rolling),fee_log=fee_log,
        unchanged_fill_assumption=True,account_entitlement_verified=False,
        mark_to_market=False,training_eligible=False,promotion_eligible=False)
