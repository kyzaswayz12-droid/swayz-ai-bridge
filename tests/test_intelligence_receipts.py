import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_receipts as receipts
from trading.scenarios import paper_audit


def capture(db,seq=1):
    return evidence.capture(db,dict(seq=seq,sid=59,scope="btc",issued=100,
        entry=120,due=720,event="fixture",features="{}",plan="{}",prediction="{}",
        candidate=None,incumbent=None),110)


def test_receipt_pending_then_settled_and_no_overwrite():
    db=sqlite3.connect(":memory:")
    evidence.setup(db)
    receipts.setup(db)
    assert capture(db)
    assert receipts.record(db,1,clock=lambda:115)
    assert not receipts.record(db,1,clock=lambda:116)
    report=receipts.report(db,119)
    assert report["decisions"]["cash"]==1 and report["no_model"]==1
    assert report["outcomes"]["pending"]==1
    assert receipts.report(db,114)["decisions"]["cash"]==0
    lesson={a:{"evidence":{"entry":"missing_book","exit":"filled"}} for a in ("enter","delay")}
    evidence.settle(db,1,740,{"learned_at":730,"net_bps":{"enter":None,"delay":None}},lesson,50)
    assert receipts.report(db,739)["outcomes"]["pending"]==1
    assert receipts.report(db,740)["outcomes"]["flat"]==1
    assert not receipts.report(db,740)["portfolio_pnl"]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT OR REPLACE INTO intelligence_receipts SELECT * FROM intelligence_receipts")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM intelligence_receipts")


def test_late_or_slow_receipt():
    db=sqlite3.connect(":memory:")
    evidence.setup(db)
    receipts.setup(db)
    assert capture(db)
    assert not receipts.record(db,1,clock=lambda:120)
    clocks=iter((115,120))
    assert not receipts.record(db,1,clock=lambda:next(clocks))
    assert db.execute("SELECT count(*) FROM intelligence_receipts").fetchone()[0]==0


def test_activation_guard():
    with pytest.raises(ValueError,match="research choices require research refitting"):
        paper_audit.run(100,intelligence_choices=True)
