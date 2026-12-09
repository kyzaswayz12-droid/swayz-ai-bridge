"""Point-in-time executed-volume and incremental fee-tier sensitivity.

No synthetic fill qualifies as real account volume. No orders are generated.
Caller-supplied eligibility and USD conversion are not independently verified.
"""
from .intelligence_fee_tiers import number, kraken_volume_case, KRAKEN_SPOT_TIERS

WINDOW=30*86400


def rolling_volume(fills, venue, account, as_of, population):
    if population not in ("paper","account_reported") or type(as_of) is not int:
        raise ValueError("invalid volume scope")
    total=number(0)
    seen={}
    excluded=0
    for f in fills:
        if (f["venue"],f["account"],f["population"])!=(venue,account,population):
            continue
        executed,observed=f["executed_at"],f["observed_at"]
        if type(executed) is not int or type(observed) is not int or observed<executed:
            raise ValueError("invalid fill chronology")
        if observed>as_of or not as_of-WINDOW<executed<=as_of:
            continue
        key=f["fill_id"]
        if not key:
            raise ValueError("missing execution identity")
        if key in seen:
            if seen[key]!=f:
                raise ValueError("conflicting duplicate fill")
            continue
        seen[key]=dict(f)
        if f.get("eligible_spot") is not True or f.get("status")!="executed":
            excluded+=1
            continue
        if f.get("side") not in ("buy","sell"):
            raise ValueError("invalid execution side")
        usd=number(f["executed_notional_usd"])
        if usd<=0 or not f.get("conversion_evidence_ref") or not f.get("execution_evidence_ref"):
            raise ValueError("missing positive executed notional or provenance")
        total+=usd
    return dict(venue=venue,account=account,as_of=as_of,population=population,
        rolling_executed_usd=str(total),unique_records=len(seen),excluded=excluded,
        account_entitlement_verified=False,promotion_eligible=False)


def next_tier_case(rolling_usd, extra_turnover_cost_bps, subsequent_turnover_usd,
                   maker_fraction=0):
    """Static sensitivity only: no forecast, no artificial volume recommendation.

    Additional turnover cost includes all incremental execution costs and
    opportunity cost supplied by caller. Assume current volume stays in window
    and future qualifying turnover receives the next tier throughout.
    """
    volume,cost_bps,future,share=map(number,(rolling_usd,extra_turnover_cost_bps,
        subsequent_turnover_usd,maker_fraction))
    if volume<0 or cost_bps<0 or future<0 or not 0<=share<=1:
        raise ValueError("invalid sensitivity assumptions")
    current=kraken_volume_case(volume)
    higher=next((t for t in KRAKEN_SPOT_TIERS if t[0]>volume),None)
    if higher is None:
        return dict(state="no_higher_volume_tier",promotion_eligible=False)
    threshold,maker,taker=higher
    gap=number(threshold)-volume
    old=number(current["maker_bps"])*share+number(current["taker_bps"])*(1-share)
    new=number(maker)*share+number(taker)*(1-share)
    savings_bps=old-new
    incremental_cost=gap*cost_bps/10000
    savings=future*savings_bps/10000
    return dict(state="hypothetical_static_sensitivity",volume_gap_usd=str(gap),
        current_fee_bps=str(old),next_fee_bps=str(new),
        incremental_cost_usd=str(incremental_cost),future_fee_savings_usd=str(savings),
        net_sensitivity_usd=str(savings-incremental_cost),
        break_even_future_turnover_usd=str(incremental_cost*10000/savings_bps) if savings_bps>0 else None,
        assumes_no_volume_expiry=True,assumes_tier_effective=True,
        account_entitlement_verified=False,trade_recommendation=False,promotion_eligible=False)
