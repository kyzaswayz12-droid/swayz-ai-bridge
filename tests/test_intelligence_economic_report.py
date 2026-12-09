import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_fast_capture as capture
from trading.scenarios import intelligence_economic_report as economics
from trading.scenarios.economic_shadow import repriced_net


def ledger():
    db=sqlite3.connect(":memory:")
    capture.setup(db)
    # Minimal read-side health schema, matching production column names.
    db.executescript("""
        CREATE TABLE intelligence_cycle(day INTEGER, observed_at INTEGER, models_created INTEGER);
        CREATE TABLE intelligence_publications(published_at INTEGER);
        CREATE TABLE intelligence_receipts(observed_at INTEGER);
    """)
    return db


def add(db,settled=False):
    evidence.append(db,"intelligence_inputs",1,101,dict(scope="fixture",issued=100,entry=110,due=200))
    db.execute("INSERT INTO fast_capture_log VALUES(1,101,'captured',9)")
    if settled:
        net=repriced_net(70,50,50)
        a=dict(outcome="loss",net_bps=net,execution={"entry":"filled","exit":"filled"},
            attribution_bps=dict(midpoint_move=80,spread_cost=5,size_cost=5,fee_cost=70-net))
        evidence.append(db,"intelligence_outcomes",1,210,dict(actions={"enter":a,"delay":a},
            simulated_per_side_fee_bps=50,fee_provenance="configured_paper_rate_not_verified_account_tier"))
    db.commit()


def read(db,as_of=300):
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return economics.report(db,as_of)


def test_capture_only_is_not_profitability():
    db=ledger()
    add(db)
    r=read(db)
    assert r["state"]=="awaiting_settlement"
    assert r["health"]["captured"]==1 and r["health"]["settled"]==0
    assert r["fee_sensitivity"]==[]
    assert r["risk"]["groups"]["fixture"]["actions"]["enter"]["pending"]==1
    assert not r["operational_integration_verified"]
    assert not r["training_eligible"]
    assert "passive_execution" in r["evidence_gaps"]


def test_settled_fee_sensitivity_reconciles():
    db=ledger()
    add(db,True)
    r=read(db)
    assert r["state"]=="descriptive_available"
    c=next(c for c in r["fee_sensitivity"] if c["action"]=="enter")
    assert c["cost_reversed"]==1 and c["attributed"]==1
    assert c["cases"]["13"]["recovered"]==1
    assert c["cases"]["50"]["mean_net_bps"]==pytest.approx(repriced_net(70,50,50))
    assert not r["portfolio_pnl"]


def test_fault_and_orphan_block():
    db=ledger()
    db.execute("INSERT INTO fast_capture_fault VALUES(1,'fault')")
    db.commit()
    assert read(db)["state"]=="blocked_integrity"
    db=ledger()
    evidence.append(db,"intelligence_outcomes",9,210,{})
    db.commit()
    assert read(db)["state"]=="blocked_orphan_outcomes"


def test_incompatible_and_transaction_guards():
    db=sqlite3.connect(":memory:")
    with pytest.raises(ValueError,match="query-only"):
        economics.report(db,300)
    db.execute("PRAGMA query_only=ON")
    with pytest.raises(ValueError,match="transaction"):
        economics.report(db,300)
    db.execute("BEGIN")
    assert economics.report(db,300)["state"]=="incompatible_ledger"
