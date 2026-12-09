import pytest
from decimal import Decimal
from trading.scenarios import intelligence_turnover as turnover


def fill(identity,executed,observed,**changes):
    result=dict(fill_id=identity,executed_at=executed,observed_at=observed,
        venue="kraken",account="fixture",population="paper",status="executed",
        eligible_spot=True,side="buy",executed_notional_usd="100",
        conversion_evidence_ref="fixture-fx",execution_evidence_ref="fixture-fill")
    result.update(changes)
    return result


def test_rolling_volume_is_point_in_time_and_population_separated():
    now=turnover.WINDOW+100
    a=fill("a",now-10,now-9)
    rows=[a,dict(a),fill("b",now-2,now-1,side="sell"),
          fill("expired",100,101),fill("future",now-1,now+1),
          fill("cancelled",now-1,now,status="cancelled"),
          fill("ineligible",now-1,now,eligible_spot=False),
          fill("real",now-1,now,population="account_reported")]
    p=turnover.rolling_volume(rows,"kraken","fixture",now,"paper")
    assert Decimal(p["rolling_executed_usd"])==200
    assert p["excluded"]==2
    assert not p["account_entitlement_verified"]
    assert Decimal(turnover.rolling_volume(rows,"kraken","fixture",now,"account_reported")["rolling_executed_usd"])==100


def test_conflicting_fill_rejected():
    a=fill("a",100,101)
    with pytest.raises(ValueError,match="conflicting"):
        turnover.rolling_volume([a,dict(a,executed_notional_usd="200")],"kraken","fixture",200,"paper")


def test_tier_sensitivity_does_not_assume_free_qualification():
    result=turnover.next_tier_case(0,80,10000)
    assert Decimal(result["volume_gap_usd"])==2500
    assert Decimal(result["incremental_cost_usd"])==20
    assert Decimal(result["future_fee_savings_usd"])==20
    assert Decimal(result["net_sensitivity_usd"])==0
    assert Decimal(result["break_even_future_turnover_usd"])==10000
    assert not result["trade_recommendation"]
    assert turnover.next_tier_case(500000000,80,100)["state"]=="no_higher_volume_tier"


def test_expired_or_unobserved_turnover_cannot_qualify():
    result=turnover.rolling_volume([fill("old",100,101),fill("late",200,turnover.WINDOW+201)],
        "kraken","fixture",turnover.WINDOW+100,"paper")
    assert Decimal(result["rolling_executed_usd"])==0
