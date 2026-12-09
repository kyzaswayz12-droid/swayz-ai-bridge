import json
import sqlite3
import pytest
from trading.scenarios import intelligence_readiness as readiness


def test_polling_sensitivity_is_read_only():
    db=sqlite3.connect(":memory:")
    db.execute("""CREATE TABLE decisions(seq INTEGER,sid INTEGER,issued INTEGER,
                entry INTEGER,due INTEGER,plan TEXT)""")
    plan={"source":"stage","venue":"coinbase","actions":{"policy":"enter"}}
    db.executemany("INSERT INTO decisions VALUES(?,?,?,?,?,?)",[
        (1,41,100,160,760,json.dumps(plan)),
        (2,41,200,320,920,json.dumps(plan)),
        (3,41,300,300,900,json.dumps(plan)),
        (4,41,400,460,1060,json.dumps(dict(plan,source="unsupported"))),
        (5,41,500,560,1160,json.dumps(plan)),
        (6,42,150,210,810,json.dumps(dict(plan,position_at_decision="long")))])
    before=list(db.iterdump())
    db.execute("PRAGMA query_only=ON")
    report=readiness.study(db,100,500)
    assert set(report["groups"])=={"41"}
    result=report["groups"]["41"]
    assert result["n"]==2 and result["invalid"]==1
    assert result["min_window_seconds"]==60
    assert result["ideal_phase_capture_fraction"]["60"]==1
    assert result["ideal_phase_capture_fraction"]["300"]==pytest.approx(.3)
    assert result["ideal_phase_capture_fraction"]["900"]==pytest.approx(.1)
    assert not report["training_eligible"]
    assert not report["promotion_eligible"]
    assert list(db.iterdump())==before


def test_invalid_parameters():
    db=sqlite3.connect(":memory:")
    with pytest.raises(ValueError):
        readiness.study(db,10,10)
    with pytest.raises(ValueError):
        readiness.study(db,10,20,intervals=(0,))
