"""Fixed-policy frequency replay on supplied execution alternatives.

Single venue/pair/population/currency per study. No dynamic sizing, future
outcome selection, order submission, or account-tier qualification. Capital
is reserved at admission and released only when the outcome becomes known.
"""
from collections import defaultdict
from .intelligence_fee_tiers import number
from .intelligence_execution_comparison import outcome, ARMS

DAY=86400


def replay(opportunities,as_of,initial_cash,arm,max_attempts_per_utc_day,min_spacing_seconds):
    if arm not in ARMS or type(as_of) is not int:
        raise ValueError("invalid study configuration")
    if type(max_attempts_per_utc_day) is not int or max_attempts_per_utc_day<1 or type(min_spacing_seconds) is not int or min_spacing_seconds<0:
        raise ValueError("invalid frequency policy")
    initial=number(initial_cash)
    if initial<=0:
        raise ValueError("invalid initial cash")
    cash=initial
    peak=initial
    drawdown=number(0)
    reserved=number(0)
    fees=number(0)
    turnover=number(0)
    pending=None
    counts=dict(eligible=0,admitted=0,frequency_limit=0,spacing_limit=0,
        capital_limit=0,overlap=0,closed=0,confirmed_no_fill=0,unresolved=0)
    day_attempts=defaultdict(int)
    last=None
    identity=None
    seen=set()
    log=[]

    def release(until):
        nonlocal pending,cash,reserved,peak,drawdown,fees,turnover
        if pending is None:
            return
        o=pending
        record=o.get("alternatives",{}).get(arm)
        if record is None or record["observed_at"]>until or o["due_at"]>until:
            return
        result=outcome(o,arm,record,until)
        if result["net_bps"] is None:
            return
        budget=number(o["budget_quote"])
        cash+=budget*(1+result["net_bps"]/10000)
        reserved=number(0)
        counts[result["state"]]+=1
        for f in record["fills"]:
            turnover+=number(f["quantity"])*number(f["price"])
            fees+=number(f["fee_quote"])
        peak=max(peak,cash)
        drawdown=max(drawdown,(peak-cash)/peak)
        pending=None

    for o in sorted(opportunities,key=lambda x:(x["observed_at"],x["opportunity_id"])):
        decision,known,entry,delay,deadline,due=(o[k] for k in
            ("decision_at","observed_at","entry_at","delayed_entry_at","passive_deadline_at","due_at"))
        if not all(type(t) is int for t in (decision,known,entry,delay,deadline,due)) or not decision<=known<entry<delay<due or not entry<=deadline<due:
            raise ValueError("invalid registered clocks")
        if known>as_of:
            continue
        key=tuple(o[k] for k in ("venue","pair","population","quote_currency"))
        if key[2] not in ("paper","synthetic","account_reported") or not o.get("evidence_ref"):
            raise ValueError("invalid opportunity provenance")
        if identity is None:
            identity=key
        if key!=identity:
            raise ValueError("mixed study scope")
        oid=o["opportunity_id"]
        if not oid or oid in seen:
            raise ValueError("duplicate opportunity")
        seen.add(oid)
        budget=number(o["budget_quote"])
        if budget<=0:
            raise ValueError("invalid budget")
        release(known)
        counts["eligible"]+=1
        day=known//DAY
        if pending is not None:
            reason="overlap"
        elif day_attempts[day]>=max_attempts_per_utc_day:
            reason="frequency_limit"
        elif last is not None and known-last<min_spacing_seconds:
            reason="spacing_limit"
        elif cash<budget:
            reason="capital_limit"
        else:
            reason="admitted"
            day_attempts[day]+=1
            last=known
            cash-=budget
            reserved=budget
            pending=o
        counts[reason]+=1
        log.append(dict(opportunity_id=oid,observed_at=known,reason=reason))
    release(as_of)
    counts["unresolved"]=int(pending is not None)
    return dict(scope=identity,arm=arm,max_attempts_per_utc_day=max_attempts_per_utc_day,
        min_spacing_seconds=min_spacing_seconds,counts=counts,initial_cash=str(initial),
        available_cash=str(cash),reserved_budget=str(reserved),
        final_equity=str(cash) if pending is None else None,
        net_return_bps=str((cash/initial-1)*10000) if pending is None else None,
        settled_drawdown_pct=str(drawdown*100),settled_turnover_quote=str(turnover),
        settled_fees_quote=str(fees),decisions=log,
        mark_to_market=False,fee_tiers_repriced=False,account_entitlement_verified=False,
        training_eligible=False,promotion_eligible=False)


def study(opportunities,as_of,initial_cash,arm,policies):
    rows=list(opportunities)
    return dict(results=[replay(rows,as_of,initial_cash,arm,p["max_attempts_per_utc_day"],
        p["min_spacing_seconds"]) for p in policies],
        mode="fixed_policy_counterfactual_frequency_replay",
        best_policy_selected=False,live_profitability_established=False,
        promotion_eligible=False)
