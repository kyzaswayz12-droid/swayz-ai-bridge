from decimal import Decimal
import pytest
from trading.scenarios import intelligence_execution_comparison as comparison


def fixture(identity="a",population="synthetic"):
    o=dict(opportunity_id=identity,venue="kraken",pair="BTC-USD",population=population,
           quote_currency="USD",budget_quote="1000",decision_at=100,observed_at=101,
           entry_at=110,delayed_entry_at=130,passive_deadline_at=140,due_at=200,
           evidence_ref="registered-fixture")
    key={k:o[k] for k in ("opportunity_id","venue","pair","population","quote_currency")}
    def arm(name,at,quantity,price,fee):
        identity=dict(key,arm=name)
        fills=[]
        if quantity:
            fills=[dict(identity,fill_id=name+"-buy",side="buy",at=at,observed_at=at+1,
                        quantity=str(quantity),price=str(price),fee_quote=str(fee),
                        liquidity="maker" if name=="passive" else "taker",evidence_ref="buy"),
                   dict(identity,fill_id=name+"-sell",side="sell",at=200,observed_at=201,
                        quantity=str(quantity),price="110",fee_quote=str(fee),
                        liquidity="taker",evidence_ref="sell")]
        return dict(identity,observed_at=202,budget_quote="1000",execution_complete=True,
                    confirmed_no_fill=not quantity,evidence_ref="execution",fills=fills)
    o["alternatives"]={"immediate":arm("immediate",110,5,100,2),
                       "delayed":arm("delayed",130,5,105,2),
                       "passive":arm("passive",120,2,99,1)}
    return o


def test_partial_fill_normalised_to_same_budget():
    r=comparison.compare([fixture()],210)
    g=r["groups"][0]
    assert g["complete"]==1
    assert Decimal(g["mean_net_bps"]["immediate"])==460
    assert Decimal(g["mean_net_bps"]["delayed"])==210
    assert Decimal(g["mean_net_bps"]["passive"])==200
    assert Decimal(g["mean_net_bps"]["cash"])==0
    assert Decimal(g["mean_passive_minus_immediate_bps"])==-260
    assert g["wins"]["immediate"]==1
    assert not r["portfolio_pnl"] and not r["training_eligible"]


def test_missing_is_not_zero_but_confirmed_no_fill_is():
    o=fixture()
    o["alternatives"]["passive"]["fills"]=[]
    g=comparison.compare([o],210)["groups"][0]
    assert g["complete"]==0 and g["incomplete_due"]==1
    assert g["mean_net_bps"]["passive"] is None
    o["alternatives"]["passive"]["confirmed_no_fill"]=True
    g=comparison.compare([o],210)["groups"][0]
    assert g["complete"]==1 and Decimal(g["mean_net_bps"]["passive"])==0


def test_pending_and_unclosed_inventory():
    o=fixture()
    assert comparison.compare([o],150)["groups"][0]["pending"]==1
    o["alternatives"]["passive"]["fills"].pop()
    g=comparison.compare([o],210)["groups"][0]
    assert g["states"]["passive"]=={"unpriced_inventory":1}
    assert g["complete"]==0


def test_reject_budget_and_clock_mismatch():
    o=fixture()
    o["alternatives"]["immediate"]["fills"][0]["price"]="300"
    with pytest.raises(ValueError,match="budget"):
        comparison.compare([o],210)
    o=fixture()
    o["alternatives"]["passive"]["fills"][0]["at"]=141
    o["alternatives"]["passive"]["fills"][0]["observed_at"]=142
    with pytest.raises(ValueError,match="entry outside"):
        comparison.compare([o],210)


def test_population_separation_and_duplicate_rejection():
    assert len(comparison.compare([fixture(),fixture(population="paper")],210)["groups"])==2
    with pytest.raises(ValueError,match="duplicate opportunity"):
        comparison.compare([fixture(),fixture()],210)
