"""Execution quality from explicit order/fill observations, not book-touch inference.

Research only. All quantities are base units, prices/fees in quote currency.
A completed observation is not proof of real account execution; populations
remain separate. No order generation, execution or promotion authority.
"""
from .intelligence_fee_tiers import number

BASE=number(10000)


def assess(order,fills,terminal,markouts,as_of,horizon_seconds=60):
    if type(as_of) is not int or type(horizon_seconds) is not int or horizon_seconds<=0:
        raise ValueError("invalid assessment clock")
    issued=order["issued_at"]
    observed=order["observed_at"]
    if not (type(issued) is type(observed) is int and issued<=observed):
        raise ValueError("invalid order clock")
    if observed>as_of:
        return None
    if order["population"] not in ("paper","account_reported","synthetic"):
        raise ValueError("invalid population")
    side=order["side"]
    if side not in ("buy","sell"):
        raise ValueError("invalid side")
    sign=1 if side=="buy" else -1
    requested=number(order["quantity"])
    arrival=number(order["arrival_midpoint"])
    if requested<=0 or arrival<=0 or not order.get("evidence_ref"):
        raise ValueError("invalid order evidence")
    identity=(order["venue"],order["pair"],order["population"],order["order_id"])
    seen={}
    quantity=notional=fees=maker_notional=marked=markout_sum=number(0)
    last_fill=issued
    terminal_known=terminal is not None and terminal["observed_at"]<=as_of
    if terminal_known:
        if not issued<=terminal["at"]<=terminal["observed_at"] or terminal["status"] not in ("filled","cancelled","expired","rejected"):
            raise ValueError("invalid terminal observation")
        if tuple(terminal[k] for k in ("venue","pair","population","order_id"))!=identity or not terminal.get("evidence_ref"):
            raise ValueError("terminal identity mismatch")
    for f in fills:
        if tuple(f[k] for k in ("venue","pair","population","order_id"))!=identity:
            raise ValueError("fill identity mismatch")
        if not issued<=f["at"]<=f["observed_at"]:
            raise ValueError("invalid fill chronology")
        if f["observed_at"]>as_of:
            continue
        if terminal_known and f["at"]>terminal["at"]:
            raise ValueError("fill after terminal event")
        fid=f["fill_id"]
        if not fid or not f.get("evidence_ref"):
            raise ValueError("missing fill evidence")
        if fid in seen:
            if seen[fid]!=f:
                raise ValueError("conflicting duplicate fill")
            continue
        seen[fid]=dict(f)
        q,p,fee=map(number,(f["quantity"],f["price"],f["fee_quote"]))
        if q<=0 or p<=0 or f["liquidity"] not in ("maker","taker") or (f["liquidity"]=="taker" and fee<0):
            raise ValueError("invalid fill economics")
        if fee<=-q*p or fee>=q*p:
            raise ValueError("invalid fee magnitude")
        quantity+=q
        notional+=q*p
        fees+=fee
        last_fill=max(last_fill,f["at"])
        if f["liquidity"]=="maker":
            maker_notional+=q*p
        m=markouts.get(fid)
        if m is not None and m["observed_at"]<=as_of:
            if (m["venue"],m["pair"],m["population"])!=identity[:3] or not m.get("evidence_ref"):
                raise ValueError("markout identity mismatch")
            if m["at"]!=f["at"]+horizon_seconds or m["observed_at"]<m["at"]:
                raise ValueError("invalid markout clock")
            mid=number(m["midpoint"])
            if mid<=0:
                raise ValueError("invalid midpoint")
            marked+=q*p
            markout_sum+=sign*q*(mid-p)
    if quantity>requested:
        raise ValueError("overfilled order")
    if terminal_known:
        status=terminal["status"]
        if status=="filled" and quantity!=requested:
            raise ValueError("filled terminal missing execution quantity")
        if status=="rejected" and quantity:
            raise ValueError("rejected order has fills")
        if status!="filled" and quantity==requested:
            raise ValueError("terminal status inconsistent with full fill")
        state="full" if quantity==requested else "partial_"+status if quantity else "unfilled_"+status
    else:
        state="pending"
    vwap=notional/quantity if quantity else None
    slippage=sign*(vwap/arrival-1)*BASE if quantity else None
    fee_bps=fees/(quantity*arrival)*BASE if quantity else None
    # Positive implementation shortfall is worse execution, regardless of side.
    # Markout sign is opposite: positive is favourable after fill, negative adverse.
    return dict(state=state,population=order["population"],filled_quantity=str(quantity),
        remaining_quantity=str(requested-quantity),fill_fraction=str(quantity/requested),
        vwap=str(vwap) if vwap is not None else None,
        maker_notional_fraction=str(maker_notional/notional) if notional else None,
        observed_fee_quote=str(fees),arrival_slippage_bps=str(slippage) if quantity else None,
        implementation_shortfall_filled_bps=str(slippage+fee_bps) if quantity else None,
        markout_bps=str(markout_sum/marked*BASE) if marked else None,
        markout_notional_coverage=str(marked/notional) if notional else None,
        horizon_seconds=horizon_seconds,last_fill_at=last_fill if quantity else None,
        unfilled_opportunity_cost_measured=False,authenticity_verified=False,
        training_eligible=False,promotion_eligible=False)
