import sqlite3
from trading.scenarios import intelligence_preflight as preflight


def test_schema_checks_do_not_create_or_modify_database(tmp_path):
    path=tmp_path/"source.sqlite"
    assert preflight.inspect_db(path,{"decisions":("seq",)})["state"]=="unavailable"
    assert not path.exists()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE decisions(seq INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO decisions VALUES(1)")
    before=path.read_bytes()
    assert preflight.inspect_db(path,{"decisions":("seq",)})["state"]=="schema_compatible"
    result=preflight.inspect_db(path,{"decisions":("seq","issued")})
    assert result["missing"]=={"decisions":["issued"]}
    assert path.read_bytes()==before


def test_missing_systemd_units(tmp_path,monkeypatch):
    monkeypatch.setattr(preflight.shutil,"which",lambda _: "/usr/bin/systemd-analyze")
    assert preflight.verify_units(tmp_path)["state"]=="missing_units"


def test_preflight_never_grants_activation(tmp_path,monkeypatch):
    source=tmp_path/"source.sqlite"
    monkeypatch.setattr(preflight,"SOURCE",source)
    monkeypatch.setattr(preflight,"OBSERVER",source)
    monkeypatch.setattr(preflight,"DEST",tmp_path/"research.sqlite")
    monkeypatch.setattr(preflight,"host",lambda: {})
    monkeypatch.setattr(preflight,"verify_units",lambda _: {"state":"passed"})
    result=preflight.report(tmp_path)
    assert not result["paths_distinct"]
    assert not result["activation_authorized"]
    assert not result["service_liveness_verified"]
    assert not result["workload_capacity_verified"]
