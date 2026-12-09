import json
import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_execution_archive as archive


def fixture():
    r,s,d=[sqlite3.connect(":memory:") for _ in range(3)]
    evidence.setup(r)
    evidence.append(r,"intelligence_inputs",1,101,
        dict(sid=0,scope="fixture",issued=100,entry=110,due=200,
             plan=dict(source="capture",quantity="0.01",fees={"coinbase":50,"kraken":80})))
    r.commit()
    r.execute("PRAGMA query_only=ON")
    s.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL,PRIMARY KEY(at,venue))")
    for at in (110,200):
        for v in archive.VENUES:
            s.execute("INSERT INTO marks VALUES(?,?,?,?)",(at,v,
                json.dumps(dict(bids=[["99","1"]],asks=[["101","1"]])),2))
    s.commit()
    s.execute("PRAGMA query_only=ON")
    return r,s,d


def snapshot(d,at):
    d.execute("PRAGMA query_only=ON")
    d.execute("BEGIN")
    try:
        return list(archive.snapshot(d,at))
    finally:
        d.rollback()
        d.execute("PRAGMA query_only=OFF")


def test_prospective_registration_and_observation_clock():
    r,s,d=fixture()
    assert archive.tick(r,s,d,105)["registered"]==1
    assert archive.tick(r,s,d,120)["marks_archived"]==2
    assert archive.tick(r,s,d,210)["marks_archived"]==2
    assert archive.tick(r,s,d,220)["marks_archived"]==0
    a=snapshot(d,205)[0]
    assert not a["complete"] and len(a["marks"])==2
    b=snapshot(d,220)[0]
    assert b["complete"]
    assert b["marks"]["coinbase",200]["observed_at"]==210
    assert b["marks"]["coinbase",200]["original_arrival_at"] is None
    assert not b["actual_fills_verified"]
    assert b["registration"]["configured_fee_bps"]["kraken"]=="80"


def test_no_late_registration_or_source_write():
    r,s,d=fixture()
    assert archive.tick(r,s,d,110)["registered"]==0
    assert snapshot(d,300)==[]
    assert r.execute("SELECT count(*) FROM intelligence_inputs").fetchone()[0]==1
    assert s.execute("SELECT count(*) FROM marks").fetchone()[0]==4


def test_missing_mark_rotation_and_immutability():
    r,s,d=fixture()
    s.execute("PRAGMA query_only=OFF")
    s.execute("DELETE FROM marks WHERE venue='coinbase' AND at=110")
    s.commit()
    s.execute("PRAGMA query_only=ON")
    archive.tick(r,s,d,105)
    assert archive.tick(r,s,d,210,limit=1)["missing_marks"]==1
    assert archive.tick(r,s,d,211,limit=1)["marks_archived"]==1
    assert archive.tick(r,s,d,212,limit=1)["marks_archived"]==1
    assert archive.tick(r,s,d,213,limit=1)["marks_archived"]==1
    assert len(snapshot(d,220)[0]["marks"])==3
    with pytest.raises(sqlite3.IntegrityError,match="append-only"):
        d.execute("DELETE FROM execution_book_marks")


def test_destination_and_query_only_guards():
    r,s,d=fixture()
    d.execute("CREATE TABLE unrelated(id INTEGER)")
    with pytest.raises(ValueError,match="dedicated"):
        archive.tick(r,s,d,105)
    r,s,d=fixture()
    s.execute("PRAGMA query_only=OFF")
    with pytest.raises(ValueError,match="query-only"):
        archive.tick(r,s,d,105)


def test_pending_queue_reconstructed_and_drained(tmp_path):
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    assert d.execute("SELECT count(*) FROM execution_pending_marks").fetchone()[0]==4
    archive.tick(r,s,d,120)
    assert d.execute("SELECT count(*) FROM execution_pending_marks").fetchone()[0]==2
    # Exercise one-time migration of an existing archive without the queue.
    d.execute("DROP TABLE execution_pending_marks")
    d.commit()
    assert archive.tick(r,s,d,210)["marks_archived"]==2
    assert d.execute("SELECT count(*) FROM execution_pending_marks").fetchone()[0]==0
    assert snapshot(d,220)[0]["complete"]


def test_registration_cursor_bounds_and_future_visibility():
    r,s,d=fixture()
    r.execute("PRAGMA query_only=OFF")
    evidence.append(r,"intelligence_inputs",2,106,
        dict(sid=0,scope="fixture",issued=105,entry=115,due=205,
             plan=dict(source="capture",quantity="0.01",fees={"coinbase":50,"kraken":80})))
    r.commit()
    r.execute("PRAGMA query_only=ON")
    a=archive.tick(r,s,d,105)
    assert a["registration_scanned"]==1 and a["registration_cursor"]==1
    assert a["registration_backlog"]
    b=archive.tick(r,s,d,116)
    assert b["registration_scanned"]==1 and b["registration_late"]==1
    assert b["registration_cursor"]==2 and not b["registration_backlog"]
    assert archive.tick(r,s,d,117)["registration_scanned"]==0
    assert len(snapshot(d,220))==1


def test_registration_cursor_rejects_highwater_regression():
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    d.execute("UPDATE execution_registration_cursor SET seq=2")
    d.commit()
    with pytest.raises(ValueError,match="highwater"):
        archive.tick(r,s,d,120)


def test_registration_anchor_detects_replaced_record():
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    r.execute("PRAGMA query_only=OFF")
    r.execute("DROP TRIGGER intelligence_inputs_update_guard")
    p=json.loads(r.execute("SELECT payload FROM intelligence_inputs WHERE seq=1").fetchone()[0])
    p["scope"]="replaced"
    r.execute("UPDATE intelligence_inputs SET payload=?,digest=? WHERE seq=1",
        (evidence.canonical(p),archive.digest([1,101,p])))
    r.commit()
    r.execute("PRAGMA query_only=ON")
    with pytest.raises(ValueError,match="anchor changed"):
        archive.tick(r,s,d,120)
    assert d.execute("SELECT count(*) FROM execution_book_marks").fetchone()[0]==0


def test_missing_anchor_fails_closed():
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    d.execute("DELETE FROM execution_registration_anchor")
    d.commit()
    with pytest.raises(ValueError,match="anchor unavailable"):
        archive.tick(r,s,d,120)
