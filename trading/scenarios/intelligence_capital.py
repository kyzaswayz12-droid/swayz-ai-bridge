"""Conservative capital accounting for isolated research fixtures.

Not a portfolio of the existing frozen experiments. Entry notional must be
provided by an executable-price study, never inferred from return bps alone.
Admission is evaluated before outcome release. Unpriced positions retain their
reservation indefinitely; no fabricated proceeds or mark-to-market values.
"""
from decimal import Decimal, InvalidOperation
from heapq import heappush, heappop


def number(value):
    try:
        result=Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid capital amount") from exc
    if not result.is_finite():
        raise ValueError("nonfinite capital amount")
    return result


def replay(opportunities, as_of, initial_cash, max_position_fraction):
    """Replay a fixed sequence of pre-entry capital requests.

    Each request contains a fixed cash commitment established by decision time,
    including fees, and a later observed net return on that exact commitment. This is an accounting
    fixture, not a claim that operational price evidence is already available.
    """
    cash=number(initial_cash)
    initial=cash
    fraction=number(max_position_fraction)
    if initial<=0 or not 0<fraction<=1:
        raise ValueError("invalid capital limits")
    reserved=Decimal(0)
    peak=initial
    drawdown=Decimal(0)
    pending=[]
    decisions=[]
    seen=set()
    counts=dict(accepted=0,cash=0,overlap=0,capital_limit=0,unpriced_entry=0,
                settled=0,unpriced_exit=0,pending=0)

    def release(until):
        nonlocal cash,reserved,peak,drawdown
        while pending and pending[0][0]<=until:
            _,seq,cost,net=heappop(pending)
            if net is None:
                counts["unpriced_exit"]+=1
                # Capital is still encumbered. Do not assume a zero return.
                continue
            reserved-=cost
            cash+=cost*(1+net/Decimal(10000))
            counts["settled"]+=1
            book=cash+reserved
            peak=max(peak,book)
            drawdown=max(drawdown,(peak-book)/peak)

    for item in sorted(opportunities,key=lambda r:(r["decision_at"],r["seq"])):
        seq=item["seq"]
        decision,entry,due=(item[k] for k in ("decision_at","entry_at","due_at"))
        observed=item.get("outcome_observed_at")
        if seq in seen or not decision<entry<due or (observed is not None and observed<due):
            raise ValueError("invalid or duplicate capital opportunity")
        seen.add(seq)
        if decision>as_of:
            continue
        release(decision)
        action=item["action"]
        if action not in ("enter","delay","cash"):
            raise ValueError("invalid action")
        cost=None
        if action=="cash":
            reason="cash"
        elif reserved>0:
            # One outstanding position globally, including delayed commitments.
            reason="overlap"
        elif item.get("entry_cash_cost") is None:
            reason="unpriced_entry"
        else:
            known=item.get("cost_known_at")
            if type(known) is not int or known>decision:
                raise ValueError("capital commitment unavailable at decision time")
            cost=number(item["entry_cash_cost"])
            if cost<=0:
                raise ValueError("invalid entry cash cost")
            reason="capital_limit" if cost>cash or cost>fraction*(cash+reserved) else "accepted"
        counts[reason]+=1
        decisions.append(dict(seq=seq,reason=reason))
        if reason!="accepted":
            continue
        cash-=cost
        reserved+=cost
        # Only read a later outcome for settlement; never for acceptance.
        if observed is not None and observed<=as_of:
            net=None if item.get("net_bps") is None else number(item["net_bps"])
            if net is not None and net< -10000:
                raise ValueError("loss exceeds unleveraged capital")
            heappush(pending,(observed,seq,cost,net))
        else:
            counts["pending"]+=1
    release(as_of)
    return dict(counts=counts,decisions=decisions,initial_cash=str(initial),
                available_cash=str(cash),encumbered_cost=str(reserved),
                settled_cost_basis_drawdown_pct=str(drawdown*100),
                complete_equity=str(cash) if reserved==0 else None,
                mark_to_market=False,promotion_eligible=False,
                mode="isolated_capital_accounting_fixture")
