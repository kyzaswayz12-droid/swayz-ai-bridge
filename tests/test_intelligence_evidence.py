import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as ie


def decision():
    return dict(seq=1, sid=59, scope="btc", issued=100, entry=120, due=720,
                event="test", features='{"spread_bps":2}', plan='{}',
                prediction='{}', candidate=None, incumbent=None)


def evidence():
    return {"enter": {"evidence": {"entry":"filled","exit":"filled"},
                      "net_bps":-5, "attribution_bps":
                      {"midpoint_move":5,"spread_cost":1,"size_cost":1,"fee_cost":8}},
            "delay": {"evidence":{"entry":"insufficient_depth","exit":"filled"}}}


def result():
    return {"learned_at":730,"net_bps":{"enter":-5,"delay":None}}


def test_prospective_capture_and_asof():
    db = sqlite3.connect(":memory:")
    ie.setup(db)
    assert not ie.capture(db, decision(), 99)
    assert not ie.capture(db, decision(), 120)
    assert ie.capture(db, decision(), 110)
    assert not ie.capture(db, decision(), 111)
    assert ie.settle(db, 1, 740, result(), evidence(), 50)
    assert not ie.settle(db, 1, 741, result(), evidence(), 50)
    assert list(ie.snapshot(db, 739)) == []
    row = list(ie.snapshot(db, 740))[0]
    assert row["outputs"]["actions"]["enter"]["positive_move_net_loss"] is True
    assert ie.counts(db, 740) == {"enter":{"win":0,"loss":1,"flat":0,"unpriced":0},
                                  "delay":{"win":0,"loss":0,"flat":0,"unpriced":1}}
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE intelligence_inputs SET observed_at=0")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM intelligence_outcomes")


def test_reject_bad_evidence():
    db = sqlite3.connect(":memory:")
    ie.setup(db)
    assert not ie.settle(db, 1, 740, result(), evidence(), 50)
    assert ie.capture(db, decision(), 110)
    with pytest.raises(ValueError):
        ie.settle(db, 1, 729, result(), evidence(), 50)
    bad = evidence()
    bad["enter"]["attribution_bps"]["fee_cost"] = 9
    with pytest.raises(ValueError):
        ie.settle(db, 1, 740, result(), bad, 50)
    assert list(ie.snapshot(db, 800)) == []


@pytest.mark.parametrize("net,outcome", [(1,"win"),(-1,"loss"),(0,"flat")])
def test_classify(net,outcome):
    assert ie.classify({"net_bps":net,"evidence":{"entry":"filled","exit":"filled"}})["outcome"] == outcome
