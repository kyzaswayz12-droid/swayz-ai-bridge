import fcntl
import json
import os
import sqlite3
from pathlib import Path
import pytest
from trading.scenarios import intelligence_economics_worker as worker
from trading.scenarios import intelligence_evidence as evidence


def fixture(tmp,monkeypatch):
    state,config,release=(tmp/x for x in ("state","config","release"))
    for p in (state,config,release):
        p.mkdir()
    sha="a"*40
    (config/"approved-archive").write_text(sha)
    (release/"RELEASE_SHA").write_text(sha)
    # Unit tests run without root in CI. Only the ownership check is simulated.
    real=Path.stat
    def mock_stat(self,*args,**kwargs):
        v=real(self,*args,**kwargs)
        if self in (config/"approved-archive",release/"RELEASE_SHA"):
            vals=list(v)
            vals[4]=0
            return os.stat_result(vals)
        return v
    monkeypatch.setattr(Path,"stat",mock_stat)
    r,s=tmp/"research.sqlite",tmp/"source.sqlite"
    with sqlite3.connect(r) as db:
        evidence.setup(db)
        db.execute("CREATE TABLE fast_capture_fault(id INTEGER,reason TEXT)")
        evidence.append(db,"intelligence_inputs",1,101,dict(sid=0,scope="fixture",
            issued=100,entry=110,due=200,plan=dict(source="capture",quantity="0.01",
                fees={"coinbase":50,"kraken":80})))
    with sqlite3.connect(s) as db:
        db.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL)")
    monkeypatch.setattr(worker,"verify_release",lambda *args: {"content_verified":True})
    monkeypatch.setattr(worker.time,"time",lambda:105)
    return state,config,release,r,s


def test_approved_archive_cycle(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    r=worker.run(*args)
    assert r["state"]=="armed" and r["initial_cursor"]==1 and r["registered"]==0
    assert not (args[0]/"IN_FLIGHT").exists()
    assert not (args[0]/"FAULT").exists()
    with sqlite3.connect(args[3]) as db:
        evidence.append(db,"intelligence_inputs",2,106,dict(sid=0,scope="fixture",
            issued=105,entry=115,due=205,plan=dict(source="capture",quantity="0.01",
                fees={"coinbase":50,"kraken":80})))
    monkeypatch.setattr(worker.time,"time",lambda:107)
    assert worker.run(*args)["registered"]==1
    assert worker.run(*args)["registered"]==0
    with sqlite3.connect(args[0]/"archive.sqlite") as db:
        assert db.execute("SELECT seq FROM execution_registrations").fetchall()==[(2,)]
        with pytest.raises(sqlite3.IntegrityError,match="immutable"):
            db.execute("UPDATE execution_trial SET started=1")


def test_stop_and_bad_approval(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    state,config,release,*_=args
    (config/"STOP").touch()
    assert worker.run(*args)["state"]=="stopped"
    (config/"STOP").unlink()
    (release/"RELEASE_SHA").write_text("b"*40)
    with pytest.raises(ValueError,match="approval mismatch"):
        worker.run(*args)
    assert not (state/"archive.sqlite").exists()


def test_interrupted_cycle_latches(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    state=args[0]
    (state/"IN_FLIGHT").write_text("a"*40)
    assert worker.run(*args)["state"]=="fault_latched"
    assert "interrupted" in json.loads((state/"FAULT").read_text())["reason"]
    assert worker.run(*args)["state"]=="fault_latched"
    assert not (state/"archive.sqlite").exists()


def test_storage_limit_and_fault_persistence(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    state=args[0]
    monkeypatch.setattr(worker,"MAX_DB_BYTES",10)
    (state/"extra").write_bytes(b"x"*20)
    with pytest.raises(ValueError,match="storage limit"):
        worker.run(*args)
    assert (state/"FAULT").exists()
    assert worker.run(*args)["state"]=="fault_latched"


def test_upstream_fault_and_alias(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    with sqlite3.connect(args[3]) as db:
        db.execute("INSERT INTO fast_capture_fault VALUES(1,'source fault')")
    with pytest.raises(ValueError,match="upstream"):
        worker.run(*args)
    assert not (args[0]/"archive.sqlite").exists()


def test_concurrent_worker_is_busy(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    with (args[0]/"worker.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        assert worker.run(*args)["state"]=="busy"


def test_hardlink_to_source_rejected(tmp_path,monkeypatch):
    args=fixture(tmp_path,monkeypatch)
    os.link(args[3],args[0]/"archive.sqlite")
    with pytest.raises(ValueError,match="aliases"):
        worker.run(*args)
    assert (args[0]/"FAULT").exists()
