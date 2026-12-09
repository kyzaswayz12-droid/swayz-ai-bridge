"""Passive order trade-print sensitivity, not an executable fill simulator.

Receipt-clock windows, explicit aggressor side and declared coverage required.
No queue position can be recovered from aggregate L2 or minute trade volume.
The zero-fill scenario remains admissible even after a trade through the limit.
"""
from .intelligence_fee_tiers import number


def assess(order,prints,coverage,as_of):
    start,end,registered=(order[k] for k in ("arrival_us","deadline_us","registered_us"))
    if not all(type(x) is int for x in (start,end,registered,as_of)) or not registered<start<end:
        raise ValueError("invalid passive clocks")
    if registered>as_of:
        return None
    venue,pair,side=(order[k] for k in ("venue","pair","side"))
    if venue not in ("coinbase","kraken") or pair!="BTC-USD" or side not in ("buy","sell"):
        raise ValueError("invalid scope")
    if order.get("population") not in ("paper","synthetic") or not order.get("evidence_ref"):
        raise ValueError("invalid order provenance")
    qty,limit=map(number,(order["quantity"],order["limit_price"]))
    if qty<=0 or limit<=0:
        raise ValueError("invalid order economics")
    if as_of<end or coverage is None or coverage["observed_us"]>as_of:
        return dict(state="pending",simulated_fill_quantity=None,actual_fill_verified=False)
    if (coverage["venue"],coverage["pair"],coverage["population"])!=(venue,pair,order["population"]):
        raise ValueError("coverage identity mismatch")
    if not coverage.get("evidence_ref") or type(coverage["observed_us"]) is not int or coverage["observed_us"]<end:
        raise ValueError("invalid coverage evidence")
    if coverage.get("complete") is not True or coverage["start_us"]>start or coverage["end_us"]<end:
        return dict(state="coverage_unknown",simulated_fill_quantity=None,actual_fill_verified=False)
    at_limit=through=number(0)
    seen={}
    for p in prints:
        if (p["venue"],p["pair"],p["population"])!=(venue,pair,order["population"]):
            raise ValueError("print identity mismatch")
        at,known=p["received_us"],p["observed_us"]
        if type(at) is not int or type(known) is not int or known<at:
            raise ValueError("invalid print clocks")
        if not start<at<end:
            continue
        if known>as_of:
            return dict(state="coverage_unknown",simulated_fill_quantity=None,actual_fill_verified=False)
        if not p.get("trade_id") or not p.get("evidence_ref"):
            raise ValueError("missing trade identity")
        if p["trade_id"] in seen:
            if seen[p["trade_id"]]!=p:
                raise ValueError("conflicting duplicate print")
            continue
        seen[p["trade_id"]]=dict(p)
        price,size=map(number,(p["price"],p["quantity"]))
        if price<=0 or size<=0 or p["aggressor_side"] not in ("buy","sell","unknown"):
            raise ValueError("invalid trade print")
        if p["aggressor_side"]=="unknown":
            return dict(state="coverage_unknown",simulated_fill_quantity=None,actual_fill_verified=False)
        if p["aggressor_side"]==side:
            continue
        if price==limit:
            at_limit+=size
        elif (side=="buy" and price<limit) or (side=="sell" and price>limit):
            through+=size
    # Scenarios only: displayed volume ahead is not verified queue priority;
    # through-volume is not a guarantee of fill on a hypothetical order.
    queue=number(order.get("assumed_queue_ahead",0))
    if queue<0:
        raise ValueError("invalid queue assumption")
    return dict(state="descriptive_trade_print_sensitivity",
        at_limit_opposing_volume=str(at_limit),through_opposing_volume=str(through),
        zero_fill_scenario="0",zero_queue_at_limit_scenario=str(min(qty,at_limit)),
        assumed_queue_at_limit_scenario=str(min(qty,max(number(0),at_limit-queue))),
        through_volume_scenario=str(min(qty,through)),
        simulated_fill_quantity=None,actual_fill_verified=False,
        queue_position_verified=False,coverage_authenticity_verified=False,
        training_eligible=False,promotion_eligible=False)
