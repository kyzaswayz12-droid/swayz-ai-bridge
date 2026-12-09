import json
import sqlite3
import pytest
from trading.scenarios import intelligence_fast_capture as fast
from trading.scenarios import intelligence_fast_settlement as settle
from trading.scenarios import intelligence_evidence as evidence


def fixture():
    src=sqlite3.connect(":memory:")
    obs=sqlite3.connect(":memory:")
    dst=sqlite3.connect(":memory:")
    src.row_factory=obs.row_factory=sqlite3.Row
    src.execute("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
        issued INTEGER,entry INTEGER,due INTEGER,event TEXT,features TEXT,plan TEXT,
        prediction TEXT,candidate TEXT,incumbent TEXT)""")
    obs.execute("""CREATE TABLE trials(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
        issued INTEGER,entry INTEGER,due INTEGER,venue TEXT,quantity REAL,fee REAL,
        context TEXT,result TEXT)""")
    obs.execute("CREATE TABLE trade_lessons(seq INTEGER PRIMARY KEY,detail TEXT)")
    fast.setup(dst)
    plan=dict(source="stage",venue="coinbase",actions={"policy":"enter"},
              quantity=.01,fees={"coinbase":50})
    for seq in (1,2):
        original=(seq,41,"scope",100,120,720,str(seq),"{}",json.dumps(plan),"{}",None,None)
        src.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",original)
        assert evidence.capture(dst,src.execute("SELECT * FROM decisions WHERE seq=?",(seq,)).fetchone(),110)
    result=dict(learned_at=730,net_bps={"enter":-5,"delay":None})
    lesson={"enter":{"evidence":{"entry":"filled","exit":"filled"},"net_bps":-5},
            "delay":{"evidence":{"entry":"missing_book","exit":"filled"}}}
    obs.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (2,41,"scope",100,120,720,"coinbase",.01,50,json.dumps({"original_event":"2"}),json.dumps(result)))
    obs.execute("INSERT INTO trade_lessons VALUES(?,?)",(2,json.dumps(lesson)))
    src.commit()
    obs.commit()
    dst.commit()
    for db in (src,obs):
        db.execute("PRAGMA query_only=ON")
    return src,obs,dst


def test_rotating_pending_and_observation_clock():
    src,obs,dst=fixture()
    before=(list(src.iterdump()),list(obs.iterdump()))
    assert settle.tick(src,obs,dst,clock=lambda:740,limit=1)["pending"]==1
    assert settle.tick(src,obs,dst,clock=lambda:740,limit=1)["settled"]==1
    assert list(evidence.snapshot(dst,739))==[]
    row=list(evidence.snapshot(dst,740))[0]
    assert row["seq"]==2 and row["captured_at"]==110 and row["observed_at"]==740
    assert row["outputs"]["actions"]["enter"]["outcome"]=="loss"
    assert row["outputs"]["actions"]["delay"]["outcome"]=="unpriced"
    assert settle.tick(src,obs,dst,clock=lambda:741,limit=1)["settled"]==0
    assert settle.tick(src,obs,dst,clock=lambda:742,limit=1)["pending"]==1
    assert (list(src.iterdump()),list(obs.iterdump()))==before


def test_identity_mismatch_and_future_result():
    src,obs,dst=fixture()
    assert settle.tick(src,obs,dst,clock=lambda:729)["pending"]==2
    obs.execute("PRAGMA query_only=OFF")
    obs.execute("UPDATE trials SET quantity=.1 WHERE seq=2")
    obs.commit()
    obs.execute("PRAGMA query_only=ON")
    assert settle.tick(src,obs,dst,clock=lambda:740)["mismatch"]==1
    assert list(evidence.snapshot(dst,800))==[]
    src.execute("PRAGMA query_only=OFF")
    with pytest.raises(ValueError,match="query-only"):
        settle.tick(src,obs,dst)


def test_latched_fault_blocks_settlement_without_deleting_inputs():
    src,obs,dst=fixture()
    dst.execute("INSERT INTO fast_capture_fault VALUES(1,'source_anchor_changed')")
    dst.commit()
    before=list(dst.iterdump())
    result=settle.tick(src,obs,dst,clock=lambda:740)
    assert result["state"]=="source_fault"
    assert result["fault"]=="source_anchor_changed"
    assert result["settled"]==0 and result["scanned"]==0
    assert list(dst.iterdump())==before
