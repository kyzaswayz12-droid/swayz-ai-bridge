from decimal import Decimal
import pytest
from trading.scenarios import intelligence_frequency as frequency


def opportunity(identity,known,net_sale="110",budget="1000",observed=None):
    entry=known+10
    due=known+100
    o=dict(opportunity_id=identity,venue="kraken",pair="BTC-USD",
           population="synthetic",quote_currency="USD",budget_quote=budget,
           decision_at=known-1,observed_at=known,entry_at=entry,
           delayed_entry_at=entry+10,passive_deadline_at=entry+20,
           due_at=due,evidence_ref="fixture")
    key={k:o[k] for k in ("opportunity_id","venue","pair","population","quote_currency")}
    key["arm"]="immediate"
    fills=[dict(key,fill_id=identity+"-buy",side="buy",at=entry,observed_at=entry+1,
                quantity="5",price="100",fee_quote="2",liquidity="taker",evidence_ref="buy"),
           dict(key,fill_id=identity+"-sell",side="sell",at=due,observed_at=due+1,
                quantity="5",price=net_sale,fee_quote="2",liquidity="taker",evidence_ref="sell")]
    o["alternatives"]={"immediate":dict(key,observed_at=observed or due+2,
         budget_quote=budget,execution_complete=True,evidence_ref="outcome",fills=fills)}
    return o


def test_frequency_limits_include_costs_and_do_not_pick_future_winner():
    rows=[opportunity("loss",100,"90"),opportunity("win",300,"120")]
    result=frequency.study(rows,500,2000,"immediate",[
        dict(max_attempts_per_utc_day=1,min_spacing_seconds=0),
        dict(max_attempts_per_utc_day=2,min_spacing_seconds=0)])
    a,b=result["results"]
    assert Decimal(a["final_equity"])==1946
    assert Decimal(b["final_equity"])==2042
    assert a["counts"]["frequency_limit"]==1
    assert Decimal(b["settled_fees_quote"])==8
    assert Decimal(b["settled_turnover_quote"])==2050
    assert Decimal(b["settled_drawdown_pct"])==Decimal("2.7")
    assert not result["best_policy_selected"]


def test_unobserved_outcome_locks_capital():
    rows=[opportunity("first",100,observed=400),opportunity("overlap",300)]
    a=frequency.replay(rows,350,2000,"immediate",10,0)
    assert a["counts"]["overlap"]==1
    assert a["counts"]["unresolved"]==1
    assert a["final_equity"] is None
    assert Decimal(a["reserved_budget"])==1000
    b=frequency.replay(rows,500,2000,"immediate",10,0)
    assert b["counts"]["overlap"]==1 and Decimal(b["final_equity"])==2046


def test_spacing_capital_and_missing_evidence():
    rows=[opportunity("a",100),opportunity("b",300)]
    assert frequency.replay(rows,500,2000,"immediate",10,300)["counts"]["spacing_limit"]==1
    assert frequency.replay(rows,500,999,"immediate",10,0)["counts"]["capital_limit"]==2
    rows[0]["alternatives"]={}
    a=frequency.replay(rows,500,2000,"immediate",10,0)
    assert a["counts"]["overlap"]==1 and a["final_equity"] is None


def test_mixed_scope_and_duplicate_rejected():
    a,b=opportunity("a",100),opportunity("b",300)
    b["venue"]="coinbase"
    with pytest.raises(ValueError,match="mixed study"):
        frequency.replay([a,b],500,2000,"immediate",10,0)
    with pytest.raises(ValueError,match="duplicate"):
        frequency.replay([a,a],500,2000,"immediate",10,0)
