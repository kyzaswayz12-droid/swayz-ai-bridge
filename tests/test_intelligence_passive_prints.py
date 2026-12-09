from decimal import Decimal
import pytest
from trading.scenarios import intelligence_passive_prints as passive


def fixture(side="buy"):
    identity=dict(venue="kraken",pair="BTC-USD",population="synthetic")
    o=dict(identity,side=side,registered_us=100,arrival_us=110,deadline_us=200,
        quantity="3",limit_price="100",assumed_queue_ahead="2",evidence_ref="order")
    c=dict(identity,start_us=110,end_us=200,observed_us=210,complete=True,evidence_ref="coverage")
    def trade(id,at,price,qty,aggressor):
        return dict(identity,trade_id=id,received_us=at,observed_us=at+1,
            price=price,quantity=qty,aggressor_side=aggressor,evidence_ref="trade")
    opposite="sell" if side=="buy" else "buy"
    p=[trade("a",120,"100","4",opposite),
       trade("b",130,"99" if side=="buy" else "101","1",opposite),
       trade("c",140,"100","10",side),
       trade("boundary",110,"100","10",opposite)]
    return o,p,c


@pytest.mark.parametrize("side",["buy","sell"])
def test_print_scenarios_never_claim_actual_fill(side):
    o,p,c=fixture(side)
    r=passive.assess(o,p+[dict(p[0])],c,220)
    assert Decimal(r["at_limit_opposing_volume"])==4
    assert Decimal(r["through_opposing_volume"])==1
    assert Decimal(r["zero_queue_at_limit_scenario"])==3
    assert Decimal(r["assumed_queue_at_limit_scenario"])==2
    assert Decimal(r["through_volume_scenario"])==1
    assert r["zero_fill_scenario"]=="0"
    assert r["simulated_fill_quantity"] is None
    assert not r["actual_fill_verified"] and not r["training_eligible"]


def test_incomplete_coverage_and_unknown_aggressor():
    o,p,c=fixture()
    assert passive.assess(o,p,c,205)["state"]=="pending"
    assert passive.assess(o,p,dict(c,complete=False),220)["state"]=="coverage_unknown"
    assert passive.assess(o,p,dict(c,start_us=111),220)["state"]=="coverage_unknown"
    p[0]["aggressor_side"]="unknown"
    assert passive.assess(o,p,c,220)["state"]=="coverage_unknown"


def test_conflicting_trade_and_identity():
    o,p,c=fixture()
    with pytest.raises(ValueError,match="conflicting"):
        passive.assess(o,p+[dict(p[0],quantity="5")],c,220)
    with pytest.raises(ValueError,match="identity"):
        passive.assess(o,[dict(p[0],venue="coinbase")],c,220)


def test_late_print_is_not_available():
    o,p,c=fixture()
    p[0]["observed_us"]=230
    assert passive.assess(o,p,c,220)["state"]=="coverage_unknown"


def test_no_prints_remain_hypothetical():
    o,p,c=fixture()
    r=passive.assess(o,[],c,220)
    assert r["zero_queue_at_limit_scenario"]=="0"
    assert r["simulated_fill_quantity"] is None
