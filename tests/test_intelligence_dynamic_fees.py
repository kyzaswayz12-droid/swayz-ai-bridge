from decimal import Decimal
import pytest
from trading.scenarios import intelligence_dynamic_fees as dynamic
from trading.scenarios.intelligence_turnover import WINDOW


def opportunity(identity,known,quantity="10",budget="2000"):
    entry=known+10
    due=known+100
    o=dict(opportunity_id=identity,venue="kraken",pair="BTC-USD",population="synthetic",
           quote_currency="USD",budget_quote=budget,decision_at=known-1,observed_at=known,
           entry_at=entry,delayed_entry_at=entry+10,passive_deadline_at=entry+20,due_at=due,
           standard_spot_eligible=True,evidence_ref="fixture")
    key={k:o[k] for k in ("opportunity_id","venue","pair","population","quote_currency")}
    key["arm"]="immediate"
    fills=[dict(key,fill_id=identity+"-buy",side="buy",at=entry,observed_at=entry+1,
                quantity=quantity,price="100",fee_quote="1",liquidity="taker",evidence_ref="buy"),
           dict(key,fill_id=identity+"-sell",side="sell",at=due,observed_at=due+1,
                quantity=quantity,price="100",fee_quote="1",liquidity="taker",evidence_ref="sell")]
    o["alternatives"]={"immediate":dict(key,observed_at=due+2,budget_quote=budget,
        execution_complete=True,evidence_ref="outcome",fills=fills)}
    return o


def test_tier_crossing_and_expiry():
    rows=[opportunity("a",100),opportunity("b",300),opportunity("c",WINDOW+500)]
    r=dynamic.replay(rows,WINDOW+700,10000,"immediate",10)
    assert [Decimal(f["fee_bps"]) for f in r["fee_log"]]==[80,80,80,60,80,80]
    assert [Decimal(f["prior_eligible_usd"]) for f in r["fee_log"]]==[0,1000,2000,3000,0,1000]
    assert Decimal(r["simulated_fees_usd"])==46
    assert Decimal(r["recorded_fees_same_fills_usd"])==6
    assert Decimal(r["final_equity"])==9954
    assert not r["account_entitlement_verified"]


def test_recognition_lag():
    rows=[opportunity("a",100),opportunity("b",300)]
    r=dynamic.replay(rows,500,10000,"immediate",10,recognition_lag_seconds=1000)
    assert all(Decimal(f["fee_bps"])==80 for f in r["fee_log"])
    assert Decimal(r["rolling_recognized_settled_volume_usd"])==0


def test_repriced_budget_failure_retains_reservation():
    rows=[opportunity("a",100,budget="1002"),opportunity("b",300)]
    r=dynamic.replay(rows,500,10000,"immediate",10)
    assert r["counts"]["unresolved"]==1
    assert r["counts"]["overlap"]==1
    assert r["final_equity"] is None
    assert Decimal(r["reserved_budget"])==1002
    assert r["fee_log"]==[]


def test_scope_and_pending_protection():
    row=opportunity("a",100)
    r=dynamic.replay([row],150,10000,"immediate",10)
    assert r["final_equity"] is None and r["fee_log"]==[]
    row["population"]="account_reported"
    with pytest.raises(ValueError,match="hypothetical"):
        dynamic.replay([row],300,10000,"immediate",10)
