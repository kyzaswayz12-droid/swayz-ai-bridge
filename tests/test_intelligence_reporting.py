import json
import subprocess
import importlib.util
from pathlib import Path
from types import SimpleNamespace

SPEC=importlib.util.spec_from_file_location("connector_health_research_test",
    Path(__file__).resolve().parents[1]/"ops"/"connector_health.py")
reporter=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reporter)


def test_missing_ledger_does_not_invoke_worker(tmp_path,monkeypatch):
    def unexpected(*args,**kwargs):
        raise AssertionError("must not invoke worker")
    monkeypatch.setattr(reporter.subprocess,"run",unexpected)
    assert "unavailable" in reporter.intelligence_lines(tmp_path)[0]


def test_valid_and_invalid_snapshots(tmp_path,monkeypatch):
    path=tmp_path/"swayz-intelligence"
    path.mkdir()
    (path/"research.sqlite").touch()
    data=dict(state="research_ledger_snapshot",as_of=100,captured=2,
        attempted_supported=3,capture_fraction=2/3,settled=1,pending=1,
        published_models=0,prospective_receipts=0,database_allocated_bytes=1048576)
    def fake(args,**kwargs):
        assert kwargs["timeout"]==5 and kwargs["check"]
        assert args[-1]==str(path/"research.sqlite")
        return SimpleNamespace(stdout=json.dumps(data))
    monkeypatch.setattr(reporter.subprocess,"run",fake)
    lines=reporter.intelligence_lines(tmp_path,now=100)
    assert "66.7%" in lines[0] and "1 pending" in lines[0]
    assert "1.00 MiB" in lines[1]
    assert "promotion eligibility not established" in lines[2]
    assert "unavailable" in reporter.intelligence_lines(tmp_path,now=161)[0]
    assert "unavailable" in reporter.intelligence_lines(tmp_path,now=99)[0]
    data.update(capture_fraction=None,captured=0,attempted_supported=0,settled=0,pending=0)
    assert "no supported admissions" in reporter.intelligence_lines(tmp_path,now=100)[0]
    data["state"]="uninitialized_or_incompatible"
    assert "unavailable" in reporter.intelligence_lines(tmp_path,now=100)[0]


def test_timeout_is_contained(tmp_path,monkeypatch):
    path=tmp_path/"swayz-intelligence"
    path.mkdir()
    (path/"research.sqlite").touch()
    def fail(*args,**kwargs):
        raise subprocess.TimeoutExpired("diagnostic",5)
    monkeypatch.setattr(reporter.subprocess,"run",fail)
    assert "diagnostic unavailable" in reporter.intelligence_lines(tmp_path)[0]


def test_fault_visible_in_report(tmp_path,monkeypatch):
    path=tmp_path/"swayz-intelligence"
    path.mkdir()
    (path/"research.sqlite").touch()
    data=dict(state="research_ledger_snapshot",as_of=100,captured=2,attempted_supported=2,capture_fraction=1,settled=1,pending=1,published_models=0,prospective_receipts=0,database_allocated_bytes=4096,capture_settlement_training_blocked=True,current_source_fault="source_anchor_changed")
    monkeypatch.setattr(reporter.subprocess,"run",lambda *a,**k: SimpleNamespace(stdout=json.dumps(data)))
    assert "SUSPENDED" in reporter.intelligence_lines(tmp_path,now=100)[0]
