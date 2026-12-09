import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_risk_diagnostics as risk


def ledger():
    db=sqlite3.connect(":memory:")
    evidence.setup(db)
    return db


def add(db,seq,start,due,net=None,settled=None):
    evidence.append(db,"intelligence_inputs",seq,start+1,
        dict(scope="fixture",issued=start,entry=start+2,due=due))
    if settled is not None:
        action=dict(outcome="unpriced" if net is None else "win" if net>0 else "loss",
            net_bps=net,execution={"entry":"filled","exit":"filled"} if net is not None else {"entry":"insufficient_depth"},
            attribution_bps=None)
        evidence.append(db,"intelligence_outcomes",seq,settled,
            dict(actions={"enter":action,"delay":action},simulated_per_side_fee_bps=50,
                 fee_provenance="configured_paper_rate_not_verified_account_tier"))
    db.commit()


def test_selection_before_outcome_availability():
    db=ledger()
    add(db,1,100,200)
    add(db,2,110,190,100,195)
    add(db,3,200,300,-20,310)
    add(db,4,300,400,-40,410)
    db.execute("PRAGMA query_only=ON")
    g=risk.report(db,500)["groups"]["fixture"]
    assert g["captured"]==4 and g["selected"]==3 and g["overlap_excluded"]==1
    a=g["actions"]["enter"]
    assert a["priced"]==2 and a["pending"]==1
    assert a["mean_bps"]==-30 and a["longest_loss_streak"]==2
    assert a["downside_rms_bps"]==pytest.approx(1000**.5)
    assert a["coverage"]==pytest.approx(2/3)


def test_unknown_interrupts_streak_and_future_outcomes_hidden():
    db=ledger()
    add(db,1,100,200,-10,210)
    add(db,2,200,300,-30,600)
    add(db,3,300,400,-20,410)
    add(db,4,400,500,None,510)
    db.execute("PRAGMA query_only=ON")
    a=risk.report(db,550)["groups"]["fixture"]["actions"]["enter"]
    assert a["longest_loss_streak"]==1
    assert a["pending"]==1 and a["unpriced"]==1
    assert a["priced"]==2


def test_query_only_and_empty_report():
    db=ledger()
    with pytest.raises(ValueError,match="query-only"):
        risk.report(db,100)
    db.execute("PRAGMA query_only=ON")
    r=risk.report(db,100)
    assert r["groups"]=={}
    assert not r["portfolio_pnl"] and not r["training_eligible"]


def test_digest_failure():
    db=ledger()
    db.execute("INSERT INTO intelligence_inputs VALUES(1,101,'{}','invalid')")
    db.execute("PRAGMA query_only=ON")
    with pytest.raises(ValueError,match="digest"):
        risk.report(db,200)


def test_metrics_profit_factor():
    m=risk.metrics([30,-10,0,-5])
    assert m["profit_factor"]==2
    assert m["wins"]==1 and m["losses"]==2 and m["flat"]==1
    assert risk.metrics([])["mean_bps"] is None
