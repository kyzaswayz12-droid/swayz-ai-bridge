import sqlite3
import pytest
from trading.scenarios import intelligence_cycle as cycle
from trading.scenarios import paper_audit


def test_daily_cycle_idempotent_and_report(monkeypatch):
    db=sqlite3.connect(":memory:")
    calls=[]
    monkeypatch.setattr(cycle.registry,"refit",lambda db,now: calls.append(now) or [])
    assert cycle.tick(db,86400)
    assert not cycle.tick(db,86500)
    assert not cycle.tick(db,100)
    assert cycle.tick(db,172800)
    assert calls==[86400,172800]
    report=cycle.report(db,172800)
    assert report["last_cycle_at"]==172800
    assert report["stored_models"]==0
    assert report["created_last_cycle"]==0
    assert report["promotion_eligible"] is False


def test_failed_cycle_rolls_back_and_can_retry(monkeypatch):
    db=sqlite3.connect(":memory:")
    cycle.setup(db)
    db.execute("CREATE TABLE fixture(value INTEGER)")
    def fail(db,now):
        db.execute("INSERT INTO fixture VALUES(1)")
        raise ValueError("bad evidence")
    monkeypatch.setattr(cycle.registry,"refit",fail)
    with pytest.raises(ValueError):
        cycle.tick(db,86400)
    assert db.execute("SELECT count(*) FROM fixture").fetchone()[0]==0
    assert db.execute("SELECT count(*) FROM intelligence_cycle").fetchone()[0]==0
    monkeypatch.setattr(cycle.registry,"refit",lambda db,now: [])
    assert cycle.tick(db,86400)


def test_refit_requires_recording():
    with pytest.raises(ValueError,match="requires intelligence recording"):
        paper_audit.run(100,intelligence_refit=True)
