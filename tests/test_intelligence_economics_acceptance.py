import json
import sqlite3
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_execution_archive as archive
from trading.scenarios import intelligence_economics_acceptance as acceptance


def fixture(missing_registration=False,missing_mark=False):
    r,s,d=[sqlite3.connect(":memory:") for _ in range(3)]
    evidence.setup(r)
    r.execute("CREATE TABLE fast_capture_fault(id INTEGER,reason TEXT)")
    s.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL,PRIMARY KEY(at,venue))")
    for seq in range(1,101):
        issued=100+seq*60
        p=dict(sid=0,scope="fixture",issued=issued,entry=issued+10,due=issued+50,
               plan=dict(source="capture",quantity="0.01",fees={"coinbase":50,"kraken":80}))
        r.execute("PRAGMA query_only=OFF")
        evidence.append(r,"intelligence_inputs",seq,issued+1,p)
        r.commit()
        r.execute("PRAGMA query_only=ON")
        if missing_registration and seq<=6:
            continue
        s.execute("PRAGMA query_only=OFF")
        for at in (p["entry"],p["due"]):
            for v in archive.VENUES:
                if missing_mark and seq<=6:
                    continue
                s.execute("INSERT INTO marks VALUES(?,?,?,?)",(at,v,json.dumps(dict(bids=[["99","1"]],asks=[["101","1"]])),1))
        s.commit()
        s.execute("PRAGMA query_only=ON")
        archive.tick(r,s,d,issued+2)
        archive.tick(r,s,d,issued+51)
    for db in (r,s,d):
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
    return r,s,d


def test_acceptance_matches_source_denominator():
    r,s,d=fixture()
    out=acceptance.assess(r,s,d,100,86500,0)
    assert out["state"]=="archive_criteria_met"
    assert out["eligible"]==out["verified_registrations"]==100
    assert out["available_source_marks"]==out["verified_retained_marks"]==400
    assert not out["activation_authorized"]
    assert not out["source_mark_completeness_verified"]


def test_late_registration_is_not_erased_from_denominator():
    r,s,d=fixture(missing_registration=True)
    out=acceptance.assess(r,s,d,100,86500,0)
    assert out["eligible"]==100 and out["verified_registrations"]==94
    assert out["state"]=="archive_criteria_not_met"


def test_incomplete_market_coverage_is_explicit():
    r,s,d=fixture(missing_mark=True)
    out=acceptance.assess(r,s,d,100,86500,0)
    assert out["source_marks_unavailable_at_review"]==24
    assert out["available_mark_fraction"]==1
    assert not out["source_mark_completeness_verified"]
    assert acceptance.assess(r,s,d,100,7000,0)["state"]=="insufficient_observations"
