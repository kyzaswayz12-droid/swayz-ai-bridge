import sqlite3
from types import SimpleNamespace
from trading.scenarios import intelligence_economics_preflight as preflight


def test_preflight_read_only_and_fail_closed(tmp_path,monkeypatch):
    w=preflight.worker
    r,s=tmp_path/"research.sqlite",tmp_path/"source.sqlite"
    config,state,release=tmp_path/"config",tmp_path/"state",tmp_path/"release"
    config.mkdir()
    release.mkdir()
    with sqlite3.connect(r) as db:
        db.execute("CREATE TABLE intelligence_inputs(seq INTEGER, observed_at INTEGER, payload TEXT, digest TEXT)")
        db.execute("CREATE TABLE fast_capture_fault(id INTEGER,reason TEXT)")
    with sqlite3.connect(s) as db:
        db.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL)")
    for key,value in dict(RESEARCH=r,SOURCE=s,CONFIG=config,STATE=state).items():
        monkeypatch.setattr(w,key,value)
    monkeypatch.setattr(preflight.integrity,"verify",lambda *a: {"content_verified":True})
    monkeypatch.setattr(preflight.common,"host",lambda:dict(available_memory_bytes=2*1024**3,disk_free_bytes=10*1024**3,cpu_count=2))
    monkeypatch.setattr(preflight.subprocess,"run",lambda *a,**k:SimpleNamespace(returncode=0,stderr=""))
    result=preflight.report(release,"a"*40,"b"*64)
    assert result["state"]=="preflight_checks_passed"
    assert not result["activation_authorized"] and not result["host_capacity_verified"]
    assert not state.exists()
    assert list(config.iterdir())==[]
    with sqlite3.connect(r) as db:
        db.execute("INSERT INTO fast_capture_fault VALUES(1,'fixture')")
    result=preflight.report(release,"a"*40,"b"*64)
    assert result["state"]=="preflight_blocked"
    assert result["checks"]["upstream_fault"] is True
