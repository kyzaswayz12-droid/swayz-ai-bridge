"""Research-only spot fee provenance and exact asymmetric fee arithmetic.

Public schedules are sensitivity scenarios, never account entitlements.
No network calls, order submission, automatic tier promotion or strategy changes.
"""
from decimal import Decimal, InvalidOperation

DAY=86400
KRAKEN_SOURCE="https://support.kraken.com/articles/cross-platform-fee-tier-changes"
# Standard spot schedule as retrieved 2026-12-09; exclude special pair schedules,
# rebates, and alternative qualifying routes in this spot-volume-only scenario.
KRAKEN_SPOT_TIERS=((0,40,80),(2500,30,60),(10000,22,38),(25000,20,35),
    (50000,15,30),(100000,12,25),(250000,10,22),(500000,8,20),
    (1000000,6,18),(2500000,4,15),(5000000,2,12),(10000000,0,10),
    (50000000,0,9),(100000000,0,8),(250000000,0,7),(400000000,0,6),(500000000,0,5))


def number(x):
    if isinstance(x,bool):
        raise ValueError("boolean amount")
    try:
        d=Decimal(str(x))
    except (InvalidOperation,ValueError) as exc:
        raise ValueError("invalid amount") from exc
    if not d.is_finite():
        raise ValueError("nonfinite amount")
    return d


def rates(maker,taker):
    maker,taker=number(maker),number(taker)
    if not -10000<maker<10000 or not 0<=taker<10000:
        raise ValueError("invalid fee rate")
    return maker,taker


def kraken_volume_case(rolling_spot_usd):
    volume=number(rolling_spot_usd)
    if volume<0:
        raise ValueError("negative volume")
    threshold,maker,taker=max((t for t in KRAKEN_SPOT_TIERS if volume>=t[0]),key=lambda t:t[0])
    return dict(venue="kraken",product="standard_spot_sensitivity",
        volume_usd=str(volume),threshold_usd=threshold,maker_bps=maker,taker_bps=taker,
        source=KRAKEN_SOURCE,source_retrieved_date="2026-12-09",
        provenance="public_schedule_hypothetical",account_verified=False,
        excluded_qualification_routes=["assets_on_platform","futures_volume","special_pair_schedule"],
        promotion_eligible=False)


def account_rate(snapshot,venue,pair,decision_at,max_age_seconds=3600):
    """Accept only explicit, timely account-rate observations; no public fallback.

    The caller must provide actual verified account evidence. This function
    validates its declared metadata, not authenticity or exchange entitlement.
    """
    if type(decision_at) is not int or type(max_age_seconds) is not int or max_age_seconds<=0:
        raise ValueError("invalid fee observation clock")
    if snapshot is None:
        return None
    if (snapshot.get("venue")!=venue or snapshot.get("pair")!=pair
        or snapshot.get("provenance")!="account_reported"
        or not snapshot.get("evidence_ref")):
        return None
    observed=snapshot.get("observed_at")
    if type(observed) is not int or not 0<=decision_at-observed<=max_age_seconds:
        return None
    maker,taker=rates(snapshot["maker_bps"],snapshot["taker_bps"])
    return dict(maker_bps=str(maker),taker_bps=str(taker),
        observed_at=observed,evidence_ref=snapshot["evidence_ref"],
        provenance="caller_supplied_account_report",authenticity_verified=False)


def effective_fee(maker_bps,taker_bps,maker_notional_fraction):
    """Weighted fee on executed notional, not order count or assumed fill probability."""
    maker,taker=rates(maker_bps,taker_bps)
    share=number(maker_notional_fraction)
    if not 0<=share<=1:
        raise ValueError("invalid maker notional fraction")
    return maker*share+taker*(1-share)


def net_bps(gross_bps,buy_fee_bps,sell_fee_bps):
    gross,buy,sell=map(number,(gross_bps,buy_fee_bps,sell_fee_bps))
    if gross<=-10000 or not all(-10000<x<10000 for x in (buy,sell)):
        raise ValueError("invalid return or fee")
    base=Decimal(10000)
    return base*((1+gross/base)*(1-sell/base)/(1+buy/base)-1)


def break_even_bps(buy_fee_bps,sell_fee_bps,target_net_bps=0):
    buy,sell,target=map(number,(buy_fee_bps,sell_fee_bps,target_net_bps))
    if target<=-10000 or not all(-10000<x<10000 for x in (buy,sell)):
        raise ValueError("invalid target or fee")
    base=Decimal(10000)
    return base*((1+target/base)*(1+buy/base)/(1-sell/base)-1)


def compare(gross_bps,original_buy_bps,original_sell_bps,maker_bps,taker_bps):
    """Identical gross executable prices: fee sensitivity only, no maker fill claims."""
    maker,taker=rates(maker_bps,taker_bps)
    original=net_bps(gross_bps,original_buy_bps,original_sell_bps)
    cases={}
    for name,buy,sell in (("taker_taker",taker,taker),("maker_taker",maker,taker),
                          ("taker_maker",taker,maker),("maker_maker",maker,maker)):
        new=net_bps(gross_bps,buy,sell)
        cases[name]=dict(net_bps=str(new),improvement_bps=str(new-original),
            break_even_gross_bps=str(break_even_bps(buy,sell)),
            maker_execution_assumed=name!="taker_taker")
    return dict(original_net_bps=str(original),cases=cases,
        mode="same_price_fee_sensitivity_only",executable_maker_fill_proven=False,
        training_eligible=False,promotion_eligible=False)
