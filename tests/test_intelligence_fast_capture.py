import json
import sqlite3
import pytest
from trading.scenarios import intelligence_fast_capture as fast


def source():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.execute("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
        issued INTEGER,entry INTEGER,due INTEGER,event TEXT,features TEXT,plan TEXT,
        prediction TEXT,candidate TEXT,incumbent TEXT)""")
    return db


def add(db,seq,issued,entry,source="stage"):
    plan=dict(source=source,venue="coinbase",actions={"policy":"enter"})
    db.execute("PRAGMA query_only=OFF")
    db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (seq,41,"scope",issued,entry,entry+600,str(seq),"{}",json.dumps(plan),"{}",None,None))
    db.commit()
    db.execute("PRAGMA query_only=ON")


def test_prospective_capture_and_restart_cursor():
    src=source()
    dst=sqlite3.connect(":memory:")
    add(src,1,100,200)
    assert fast.tick(src,dst,clock=lambda:110)["cursor"]==1
    assert dst.execute("SELECT count(*) FROM intelligence_inputs").fetchone()[0]==0
    add(src,2,120,200)
    add(src,3,130,140)
    add(src,4,135,200,source="unsupported")
    before=list(src.iterdump())
    first=fast.tick(src,dst,clock=lambda:150,limit=2)
    assert first==dict(state="observed",scanned=2,captured=1,late=1,unsupported=0,cursor=3)
    second=fast.tick(src,dst,clock=lambda:151)
    assert second["unsupported"]==1 and second["cursor"]==4
    assert fast.tick(src,dst,clock=lambda:152)["scanned"]==0
    assert dst.execute("SELECT seq,lead_seconds FROM fast_capture_log ORDER BY seq").fetchall()==[(2,50),(3,-10)]
    assert list(src.iterdump())==before


def test_future_clock_does_not_advance():
    src=source()
    dst=sqlite3.connect(":memory:")
    src.execute("PRAGMA query_only=ON")
    fast.tick(src,dst,clock=lambda:100)
    add(src,1,120,180)
    result=fast.tick(src,dst,clock=lambda:110)
    assert result["state"]=="future_source_clock" and result["cursor"]==0
    assert fast.tick(src,dst,clock=lambda:130)["captured"]==1


def test_readonly_required_and_batch_bound():
    src=source()
    dst=sqlite3.connect(":memory:")
    with pytest.raises(ValueError,match="query-only"):
        fast.tick(src,dst)
    src.execute("PRAGMA query_only=ON")
    with pytest.raises(ValueError):
        fast.tick(src,dst,limit=1001)
