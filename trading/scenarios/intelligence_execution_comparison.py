"""Matched, cash-budget-normalised execution alternatives.

Explicit supplied buy/sell executions only; no passive fill inference, order
submission, model training or trading authority. All cash and fees in quote
currency, no leverage or short selling. Each alternative is an isolated
counterfactual, not simultaneous positions or portfolio performance.
"""
from .intelligence_fee_tiers import number

ARMS=("immediate","delayed","passive")
BASE=number(10000)


def outcome(opportunity,arm,record,as_of):
    if record is None:
        return dict(state="missing",net_bps=None)
    identity=("opportunity_id","venue","pair","population","quote_currency")
    if any(record[k]!=opportunity[k] for k in identity) or record["arm"]!=arm:
        raise ValueError("comparison identity mismatch")
    observed=record["observed_at"]
    due=opportunity["due_at"]
    if type(observed) is not int or observed<due:
        raise ValueError("invalid outcome clock")
    if observed>as_of:
        return dict(state="pending",net_bps=None)
    if not record.get("evidence_ref") or record.get("execution_complete") is not True:
        return dict(state="unpriced",net_bps=None)
    budget=number(opportunity["budget_quote"])
    if number(record["budget_quote"])!=budget:
        raise ValueError("budget mismatch")
    buy=number(0)
    sell=number(0)
    bought=number(0)
    sold=number(0)
    seen=set()
    entry=opportunity["entry_at"]
    deadline=opportunity["passive_deadline_at"]
    delayed=opportunity["delayed_entry_at"]
    for f in record["fills"]:
        if any(f[k]!=record[k] for k in (*identity,"arm")):
            raise ValueError("fill identity mismatch")
        fid=f["fill_id"]
        if not fid or fid in seen or not f.get("evidence_ref"):
            raise ValueError("duplicate or unidentified fill")
        seen.add(fid)
        at,known=f["at"],f["observed_at"]
        if type(at) is not int or type(known) is not int or not entry<=at<=known<=observed:
            raise ValueError("invalid fill clock")
        qty,price,fee=map(number,(f["quantity"],f["price"],f["fee_quote"]))
        if qty<=0 or price<=0 or not -qty*price<fee<qty*price:
            raise ValueError("invalid fill economics")
        if f["liquidity"] not in ("maker","taker") or (fee<0 and f["liquidity"]!="maker"):
            raise ValueError("invalid liquidity or fee")
        if f["side"]=="buy":
            if arm=="immediate" and at!=entry or arm=="delayed" and at!=delayed or arm=="passive" and not entry<=at<=deadline:
                raise ValueError("entry outside registered window")
            if (arm=="passive")!=(f["liquidity"]=="maker"):
                raise ValueError("entry liquidity mismatch")
            bought+=qty
            buy+=qty*price+fee
        elif f["side"]=="sell":
            if at!=due or f["liquidity"]!="taker":
                raise ValueError("exit outside common taker liquidation")
            sold+=qty
            sell+=qty*price-fee
        else:
            raise ValueError("invalid fill side")
    if buy>budget:
        raise ValueError("capital budget exceeded")
    if sold>bought:
        raise ValueError("uncovered sale")
    if bought!=sold:
        return dict(state="unpriced_inventory",net_bps=None)
    if not bought:
        if record.get("confirmed_no_fill") is not True:
            return dict(state="unpriced",net_bps=None)
        return dict(state="confirmed_no_fill",net_bps=number(0))
    return dict(state="closed",net_bps=(sell-buy)/budget*BASE,
                unused_cash_quote=str(budget-buy))


def compare(opportunities,as_of):
    if type(as_of) is not int:
        raise ValueError("invalid as-of")
    groups={}
    seen=set()
    for o in opportunities:
        decision,entry,delay,deadline,due,known=(o[k] for k in ("decision_at","entry_at","delayed_entry_at","passive_deadline_at","due_at","observed_at"))
        if not all(type(t) is int for t in (decision,entry,delay,deadline,due,known)) or not decision<=known<entry<delay<due or not entry<=deadline<due:
            raise ValueError("invalid registered clocks")
        if known>as_of:
            continue
        if o["population"] not in ("synthetic","paper","account_reported") or not o.get("evidence_ref") or number(o["budget_quote"])<=0:
            raise ValueError("invalid opportunity")
        identity=(o["venue"],o["pair"],o["population"],o["opportunity_id"])
        if identity in seen:
            raise ValueError("duplicate opportunity")
        seen.add(identity)
        key=identity[:3]+(o["quote_currency"],str(number(o["budget_quote"])),entry-decision,delay-entry,deadline-entry,due-entry)
        g=groups.setdefault(key,dict(attempts=0,pending=0,complete=0,
            states={a:{} for a in ARMS},sums={a:number(0) for a in (*ARMS,"cash")},
            beats_cash={a:0 for a in ARMS},wins={a:0 for a in (*ARMS,"cash")},ties=0))
        g["attempts"]+=1
        if due>as_of:
            g["pending"]+=1
            continue
        results={a:outcome(o,a,o.get("alternatives",{}).get(a),as_of) for a in ARMS}
        for a,r in results.items():
            state=r["state"]
            g["states"][a][state]=g["states"][a].get(state,0)+1
        if any(r["net_bps"] is None for r in results.values()):
            continue
        g["complete"]+=1
        returns={a:r["net_bps"] for a,r in results.items()}
        returns["cash"]=number(0)
        for a,v in returns.items():
            g["sums"][a]+=v
            if a!="cash":
                g["beats_cash"][a]+=int(v>0)
        winners=[a for a,v in returns.items() if v==max(returns.values())]
        if len(winners)==1:
            g["wins"][winners[0]]+=1
        else:
            g["ties"]+=1
    report=[]
    for key,g in sorted(groups.items()):
        n=g["complete"]
        sums=g.pop("sums")
        report.append(dict(venue=key[0],pair=key[1],population=key[2],
            quote_currency=key[3],budget_quote=key[4],entry_delay_seconds=key[5],
            delayed_wait_seconds=key[6],passive_timeout_seconds=key[7],holding_seconds=key[8],
            **g,incomplete_due=g["attempts"]-g["pending"]-n,
            mean_net_bps={a:str(v/n) if n else None for a,v in sums.items()},
            mean_passive_minus_immediate_bps=str((sums["passive"]-sums["immediate"])/n) if n else None))
    return dict(groups=report,mode="matched_supplied_counterfactuals_only",
        overlapping_windows_possible=True,authenticity_verified=False,
        training_eligible=False,promotion_eligible=False,portfolio_pnl=False)
