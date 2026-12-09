import pytest
from decimal import Decimal
from trading.scenarios import intelligence_execution_quality as quality


def fixture(side="buy"):
    identity=dict(venue="kraken",pair="BTC-USD",population="synthetic",order_id="order1")
    order=dict(identity,issued_at=100,observed_at=100,side=side,quantity="2",
               arrival_midpoint="100",evidence_ref="order-fixture")
    f=dict(identity,fill_id="fill1",at=110,observed_at=111,quantity="1",
           price="101",fee_quote=".1",liquidity="maker",evidence_ref="fill-fixture")
    terminal=dict(identity,at=120,observed_at=121,status="cancelled",evidence_ref="terminal-fixture")
    mark=dict(venue="kraken",pair="BTC-USD",population="synthetic",
              at=170,observed_at=171,midpoint="99",evidence_ref="mark-fixture")
    return order,f,terminal,mark


def test_partial_cancel_and_adverse_selection():
    order,f,terminal,m=fixture()
    r=quality.assess(order,[f,dict(f)],terminal,{"fill1":m},200)
    assert r["state"]=="partial_cancelled"
    assert Decimal(r["filled_quantity"])==1
    assert Decimal(r["fill_fraction"])==Decimal(".5")
    assert Decimal(r["arrival_slippage_bps"])==100
    assert Decimal(r["implementation_shortfall_filled_bps"])==110
    assert Decimal(r["markout_bps"])<0
    assert Decimal(r["markout_notional_coverage"])==1
    assert not r["unfilled_opportunity_cost_measured"]
    assert not r["training_eligible"]


def test_asof_pending_and_future_markout():
    order,f,terminal,m=fixture()
    r=quality.assess(order,[f],terminal,{"fill1":m},115)
    assert r["state"]=="pending" and r["markout_bps"] is None
    r=quality.assess(order,[f],terminal,{"fill1":m},105)
    assert Decimal(r["filled_quantity"])==0
    assert r["vwap"] is None and r["implementation_shortfall_filled_bps"] is None


def test_sell_sign_and_mixed_liquidity():
    order,f,terminal,m=fixture("sell")
    f2=dict(f,fill_id="fill2",price="99",liquidity="taker",fee_quote=".2",at=112,observed_at=113)
    terminal["status"]="filled"
    r=quality.assess(order,[f,f2],terminal,{"fill1":m},200)
    assert r["state"]=="full"
    assert Decimal(r["vwap"])==100
    assert Decimal(r["maker_notional_fraction"])==Decimal("101")/200
    assert Decimal(r["implementation_shortfall_filled_bps"])==15
    assert Decimal(r["markout_bps"])>0
    assert Decimal(r["markout_notional_coverage"])==Decimal("101")/200


def test_invalid_execution_evidence_rejected():
    order,f,terminal,m=fixture()
    with pytest.raises(ValueError,match="conflicting"):
        quality.assess(order,[f,dict(f,price="102")],terminal,{},200)
    with pytest.raises(ValueError,match="overfilled"):
        quality.assess(order,[dict(f,quantity="3")],terminal,{},200)
    with pytest.raises(ValueError,match="identity"):
        quality.assess(order,[dict(f,population="paper")],terminal,{},200)
    with pytest.raises(ValueError,match="markout clock"):
        quality.assess(order,[f],terminal,{"fill1":dict(m,at=169)},200)
    with pytest.raises(ValueError,match="after terminal"):
        quality.assess(order,[dict(f,at=122,observed_at=123)],terminal,{},200)
