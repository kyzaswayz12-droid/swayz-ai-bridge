"""Descriptive passive execution cohort and opportunity shortfall.

Consumes explicit supplied order/fill/terminal observations only. Pending
orders remain unknown. No order placement or book-touch fill inference.
"""
from math import sqrt
from .intelligence_execution_quality import assess
from .intelligence_fee_tiers import number


def wilson(success,n):
    if not n:
        return None
    p=success/n
    z=1.959963984540054
    denom=1+z*z/n
    centre=(p+z*z/(2*n))/denom
    half=z*sqrt(p*(1-p)/n+z*z/(4*n*n))/denom
    return [max(0.,centre-half),min(1.,centre+half)]


def opportunity(order,quality,mark,as_of):
    """Mark unfilled quantity against the predeclared deadline midpoint.

    This is a benchmark-relative opportunity cost, not executable P&L.
    Only terminal, fully observed orders are eligible.
    """
    if quality["state"]=="pending":
        return None
    requested=number(order["quantity"])
    remaining=number(quality["remaining_quantity"])
    filled=requested-remaining
    arrival=number(order["arrival_midpoint"])
    sign=1 if order["side"]=="buy" else -1
    if remaining:
        if mark is None or mark["observed_at"]>as_of:
            return None
        if (mark["venue"],mark["pair"],mark["population"])!=(order["venue"],order["pair"],order["population"]):
            raise ValueError("opportunity mark identity mismatch")
        if mark["at"]!=order["deadline_at"] or not mark["at"]<=mark["observed_at"] or not mark.get("evidence_ref"):
            raise ValueError("invalid deadline mark")
        midpoint=number(mark["midpoint"])
        if midpoint<=0:
            raise ValueError("invalid deadline midpoint")
        missed=sign*remaining*(midpoint-arrival)
    else:
        missed=number(0)
    execution=number(quality["implementation_shortfall_filled_bps"])*filled*arrival/10000 if filled else number(0)
    return dict(unfilled_cost_quote=str(missed),filled_cost_quote=str(execution),
        total_shortfall_bps=str((missed+execution)/(requested*arrival)*10000),
        benchmark="deadline_midpoint_not_executable",portfolio_pnl=False)


def cohort(items,as_of):
    """One fixed venue/pair/population/side/timeout/strategy cohort per group.

    Wilson intervals are descriptive only: overlapping orders may be dependent.
    Pending or incomplete orders are retained in unconditional bounds.
    """
    if type(as_of) is not int:
        raise ValueError("invalid as-of")
    groups={}
    identities=set()
    for item in items:
        o=item["order"]
        if o["observed_at"]>as_of:
            continue
        if o.get("strategy")!="post_only" or not o.get("strategy_evidence_ref"):
            continue
        issued,deadline=o["issued_at"],o["deadline_at"]
        if type(issued) is not int or type(deadline) is not int or deadline<=issued or o["observed_at"]>deadline:
            raise ValueError("invalid registered deadline")
        identity=(o["venue"],o["pair"],o["population"],o["order_id"])
        if identity in identities:
            raise ValueError("duplicate order")
        identities.add(identity)
        terminal=item.get("terminal")
        # A terminal after the planned deadline cannot establish deadline fill status.
        if terminal is not None and terminal["observed_at"]<=as_of and terminal["at"]>deadline:
            terminal=None
        fills=[f for f in item["fills"] if f["at"]<=deadline]
        q=assess(o,fills,terminal,item.get("markouts",{}),as_of)
        key=identity[:3]+(o["side"],deadline-issued)
        g=groups.setdefault(key,dict(attempts=0,terminal=0,pending=0,full=0,partial=0,
            unfilled=0,any_fill=0,opportunity_priced=0,shortfall_sum=number(0),
            quantity_requested=number(0),quantity_filled=number(0)))
        g["attempts"]+=1
        g["quantity_requested"]+=number(o["quantity"])
        g["quantity_filled"]+=number(q["filled_quantity"])
        if q["maker_notional_fraction"] is not None and number(q["maker_notional_fraction"])!=1:
            raise ValueError("post-only cohort contains taker execution")
        if q["state"]=="pending":
            g["pending"]+=1
            continue
        g["terminal"]+=1
        state="full" if q["state"]=="full" else "partial" if q["state"].startswith("partial_") else "unfilled"
        g[state]+=1
        g["any_fill"]+=int(state!="unfilled")
        cost=opportunity(o,q,item.get("deadline_mark"),as_of)
        if cost is not None:
            g["opportunity_priced"]+=1
            g["shortfall_sum"]+=number(cost["total_shortfall_bps"])
    result=[]
    for key,g in sorted(groups.items()):
        n=g["terminal"]
        attempts=g["attempts"]
        result.append(dict(venue=key[0],pair=key[1],population=key[2],side=key[3],
            timeout_seconds=key[4],attempts=attempts,terminal=n,pending=g["pending"],
            full=g["full"],partial=g["partial"],unfilled=g["unfilled"],
            terminal_any_fill_fraction=g["any_fill"]/n if n else None,
            terminal_full_fill_fraction=g["full"]/n if n else None,
            descriptive_any_fill_wilson95=wilson(g["any_fill"],n),
            any_fill_fraction_bounds=[g["any_fill"]/attempts,(g["any_fill"]+g["pending"])/attempts],
            observed_quantity_fill_fraction=str(g["quantity_filled"]/g["quantity_requested"]),
            opportunity_priced=g["opportunity_priced"],
            mean_priced_shortfall_bps=str(g["shortfall_sum"]/g["opportunity_priced"]) if g["opportunity_priced"] else None))
    return dict(groups=result,mode="descriptive_explicit_order_evidence",
        dependence_possible=True,authenticity_verified=False,training_eligible=False,
        promotion_eligible=False,portfolio_pnl=False)
