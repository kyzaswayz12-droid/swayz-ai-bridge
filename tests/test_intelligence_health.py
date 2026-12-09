import json
import sqlite3
import pytest
from trading.scenarios import intelligence_health as health
from trading.scenarios import intelligence_worker as worker
from trading.scenarios import intelligence_evidence as evidence


def test_uninitialized_and_read_only():
    db=sqlite3.connect(":memory:")
    with pytest.raises(ValueError,match="query-only"):
        health.report(db,100)
    db.execute("PRAGMA query_only=ON")
    result=health.report(db,100)
    assert result["state"]=="uninitialized_or_incompatible"
    assert not result["promotion_eligible"]


def test_capture_settlement_and_asof_reconciliation():
    db=sqlite3.connect(":memory:")
    worker.setup(db)
    for seq in (1,2):
        assert evidence.capture(db,dict(seq=seq,sid=41,scope="fixture",
            issued=100,entry=180,due=780,event=str(seq),features="{}",
            plan="{}",prediction="{}",candidate=None,incumbent=None),110)
        db.execute("INSERT INTO fast_capture_log VALUES(?,?,?,?)",
                   (seq,110,"captured",70))
    db.execute("INSERT INTO fast_capture_log VALUES(?,?,?,?)",
               (3,200,"late_or_invalid",-20))
    lesson={a:{"evidence":{"entry":"missing_book","exit":"filled"}} for a in ("enter","delay")}
    evidence.settle(db,1,800,{"learned_at":790,"net_bps":{"enter":None,"delay":None}},lesson,50)
    db.execute("INSERT INTO intelligence_cycle VALUES(?,?,?)",(0,850,0))
    db.commit()
    before=list(db.iterdump())
    db.execute("PRAGMA query_only=ON")
    early=health.report(db,150)
    assert early["capture_fraction"]==1
    assert early["pending"]==2 and early["settled"]==0
    assert early["oldest_pending_overdue_seconds"]==0
    result=health.report(db,900)
    assert result["capture_fraction"]==pytest.approx(2/3)
    assert result["captured"]==2 and result["settled"]==1 and result["pending"]==1
    assert result["oldest_pending_due"]==780
    assert result["oldest_pending_overdue_seconds"]==120
    assert result["last_supported_observation_age_seconds"]==700
    assert result["last_training_cycle_at"]==850
    assert result["models_created_last_cycle"]==0
    assert result["capture_log_reconciles"]
    assert not result["service_liveness_verified"]
    assert not result["host_resources_verified"]
    assert not result["promotion_eligible"]
    assert list(db.iterdump())==before


def test_empty_ledger_does_not_claim_failure_or_success():
    db=sqlite3.connect(":memory:")
    worker.setup(db)
    db.execute("PRAGMA query_only=ON")
    result=health.report(db,100)
    assert result["capture_fraction"] is None
    assert result["last_supported_observation_age_seconds"] is None
    assert result["oldest_pending_due"] is None
    assert result["last_training_cycle_at"] is None
    assert result["published_models"]==0
    assert result["capture_log_reconciles"]
