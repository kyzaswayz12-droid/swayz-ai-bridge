"""Matched Coinbase/Kraken taker round trips from explicit book snapshots.

Research-only BTC-USD long spot, fixed base quantity and common cash budget.
Books are sampled evidence, not actual fills. No transfers, cross-venue
arbitrage, account authentication or order submission.
"""
from .intelligence_fee_tiers import number, rates

VENUES=("coinbase","kraken")


def walk(levels,quantity,side):
    remaining=quantity
    value=number(0)
    previous=None
    for level in levels:
        price,size=map(number,level)
        if price<=0 or size<=0:
            raise ValueError("invalid book level")
        if previous is not None and (price<=previous if side=="asks" else price>=previous):
            raise ValueError("unordered or duplicate price levels")
        previous=price
        take=min(remaining,size)
        value+=take*price
        remaining-=take
    return value if not remaining else None


def book(snapshot,venue,at,as_of,quantity,side):
    if snapshot is None:
        return None,"missing_book"
    if snapshot["venue"]!=venue or snapshot["pair"]!="BTC-USD" or snapshot["at"]!=at:
        raise ValueError("book identity mismatch")
    known=snapshot["observed_at"]
    if type(known) is not int or known<at or not snapshot.get("evidence_ref"):
        raise ValueError("invalid book chronology or provenance")
    if known>as_of:
        return None,"pending_book"
    if snapshot.get("coverage_complete") is not True:
        return None,"incomplete_book"
    bids=snapshot["bids"]
    asks=snapshot["asks"]
    if not bids or not asks:
        return None,"insufficient_depth"
    bid,ask=number(bids[0][0]),number(asks[0][0])
    if bid<=0 or ask<=bid:
        raise ValueError("crossed or invalid book")
    # Validate both sides, even if only one is used.
    walk(bids,quantity,"bids")
    walk(asks,quantity,"asks")
    value=walk(snapshot[side],quantity,side)
    if value is None:
        return None,"insufficient_depth"
    return dict(notional=value,mid=(bid+ask)/2,touch=ask if side=="asks" else bid),"priced"


def fee(snapshot,venue,at,max_age):
    if snapshot is None:
        return None
    if snapshot["venue"]!=venue or snapshot["pair"]!="BTC-USD":
        raise ValueError("fee identity mismatch")
    known=snapshot["observed_at"]
    if type(known) is not int or not snapshot.get("evidence_ref"):
        raise ValueError("invalid fee provenance")
    if not 0<=at-known<=max_age:
        return None
    if snapshot["provenance"] not in ("hypothetical","configured_paper","account_reported"):
        raise ValueError("invalid fee population")
    _,taker=rates(0,snapshot["taker_bps"])
    return taker,snapshot["provenance"]


def evaluate(o,venue,as_of,max_fee_age):
    record=o.get("venues",{}).get(venue)
    if record is None:
        return dict(state="missing_venue",net_bps=None)
    quantity=number(o["quantity"])
    budget=number(o["budget_usd"])
    # Prefunded balance is a registered research input, not a live account check.
    balance=record.get("balance")
    if balance is None:
        return dict(state="missing_balance",net_bps=None)
    if balance["venue"]!=venue or balance["currency"]!="USD" or not balance.get("evidence_ref"):
        raise ValueError("balance identity mismatch")
    known=balance["observed_at"]
    if type(known) is not int:
        raise ValueError("invalid balance clock")
    if known>o["decision_at"] or o["decision_at"]-known>max_fee_age:
        return dict(state="balance_unavailable_at_decision",net_bps=None)
    available=number(balance["amount"])
    if available<0:
        raise ValueError("negative balance")
    if available<budget:
        return dict(state="capital_limit",net_bps=None)
    buy,bs=book(record.get("entry_book"),venue,o["entry_at"],as_of,quantity,"asks")
    sell,ss=book(record.get("exit_book"),venue,o["due_at"],as_of,quantity,"bids")
    if buy is None or sell is None:
        return dict(state=bs if buy is None else ss,entry_state=bs,exit_state=ss,net_bps=None)
    bf=fee(record.get("entry_fee"),venue,o["entry_at"],max_fee_age)
    sf=fee(record.get("exit_fee"),venue,o["due_at"],max_fee_age)
    if bf is None or sf is None:
        return dict(state="missing_or_stale_fee",net_bps=None)
    if bf[1]!=sf[1] or bf[1]!=o["fee_population"]:
        raise ValueError("mixed fee provenance")
    priced=price_round_trip(buy,sell,quantity,bf[0],sf[0])
    if number(priced["cash_cost_usd"])>budget:
        return dict(state="capital_limit",net_bps=None)
    return dict(priced,net_bps=number(priced["net_usd"])/budget*10000)


def price_round_trip(buy,sell,quantity,buy_rate,sell_rate):
    """Shared price attribution without pretending a cash budget exists."""
    quantity=number(quantity)
    _,buy_rate=rates(0,buy_rate)
    _,sell_rate=rates(0,sell_rate)
    if quantity<=0:
        raise ValueError("invalid quantity")
    buy_fee=buy["notional"]*buy_rate/10000
    sell_fee=sell["notional"]*sell_rate/10000
    cost=buy["notional"]+buy_fee
    gross=sell["notional"]-buy["notional"]
    spread=quantity*((buy["touch"]-buy["mid"])+(sell["mid"]-sell["touch"]))
    depth=(buy["notional"]-quantity*buy["touch"])+(quantity*sell["touch"]-sell["notional"])
    midpoint=quantity*(sell["mid"]-buy["mid"])
    net=gross-buy_fee-sell_fee
    return dict(state="priced",return_on_entry_cost_bps=str(net/cost*10000),
        net_usd=str(net),midpoint_move_usd=str(midpoint),
        spread_cost_usd=str(spread),depth_cost_usd=str(depth),
        fee_cost_usd=str(buy_fee+sell_fee),cash_cost_usd=str(cost),
        entry_vwap=str(buy["notional"]/quantity),exit_vwap=str(sell["notional"]/quantity))


def compare(opportunities,as_of,max_fee_age_seconds=3600):
    if type(as_of) is not int or type(max_fee_age_seconds) is not int or max_fee_age_seconds<=0:
        raise ValueError("invalid study clocks")
    seen=set()
    groups={}
    for o in opportunities:
        decision,known,entry,due=(o[k] for k in ("decision_at","observed_at","entry_at","due_at"))
        if not all(type(t) is int for t in (decision,known,entry,due)) or not decision<=known<entry<due:
            raise ValueError("invalid registered opportunity")
        if known>as_of:
            continue
        if o["pair"]!="BTC-USD" or o["population"] not in ("paper","synthetic") or o["fee_population"] not in ("hypothetical","configured_paper","account_reported") or not o.get("evidence_ref"):
            raise ValueError("invalid study scope")
        q,b=map(number,(o["quantity"],o["budget_usd"]))
        if q<=0 or b<=0:
            raise ValueError("invalid quantity or budget")
        oid=(o["population"],o["opportunity_id"])
        if not oid[1] or oid in seen:
            raise ValueError("duplicate opportunity")
        seen.add(oid)
        key=(o["population"],o["fee_population"],q,b,entry-decision,due-entry)
        g=groups.setdefault(key,dict(attempts=0,pending=0,matched=0,coinbase_only=0,
            kraken_only=0,neither=0,coinbase_better=0,kraken_better=0,ties=0,
            sums={v:number(0) for v in VENUES},states={v:{} for v in VENUES}))
        g["attempts"]+=1
        if due>as_of:
            g["pending"]+=1
            continue
        r={v:evaluate(o,v,as_of,max_fee_age_seconds) for v in VENUES}
        for v in VENUES:
            state=r[v]["state"]
            g["states"][v][state]=g["states"][v].get(state,0)+1
        c,k=(r[v]["net_bps"] for v in VENUES)
        if c is None or k is None:
            g["coinbase_only" if c is not None else "kraken_only" if k is not None else "neither"]+=1
            continue
        g["matched"]+=1
        g["sums"]["coinbase"]+=c
        g["sums"]["kraken"]+=k
        g["coinbase_better" if c>k else "kraken_better" if k>c else "ties"]+=1
    result=[]
    for key,g in sorted(groups.items()):
        n=g["matched"]
        sums=g.pop("sums")
        result.append(dict(population=key[0],fee_population=key[1],quantity=str(key[2]),
            budget_usd=str(key[3]),entry_delay_seconds=key[4],holding_seconds=key[5],**g,
            mean_net_bps={v:str(sums[v]/n) if n else None for v in VENUES},
            mean_coinbase_minus_kraken_bps=str((sums["coinbase"]-sums["kraken"])/n) if n else None))
    return dict(groups=result,mode="matched_sampled_book_sensitivity",
        actual_fills_verified=False,account_entitlement_verified=False,
        capital_transfers_modelled=False,portfolio_pnl=False,
        overlapping_windows_possible=True,training_eligible=False,promotion_eligible=False)
