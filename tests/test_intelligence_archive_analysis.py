import sqlite3
import json
from decimal import Decimal
import pytest
from trading.scenarios import intelligence_evidence as evidence
from trading.scenarios import intelligence_execution_archive as archive
from trading.scenarios import intelligence_archive_analysis as analysis


def fixture():
    r,s,d=[sqlite3.connect(":memory:") for _ in range(3)]
    evidence.setup(r)
    evidence.append(r,"intelligence_inputs",1,101,dict(sid=0,scope="fixture",
        issued=100,entry=110,due=200,plan=dict(source="capture",quantity="2",
        fees={"coinbase":50,"kraken":80})))
    r.commit()
    r.execute("PRAGMA query_only=ON")
    s.execute("CREATE TABLE marks(at INTEGER,venue TEXT,book TEXT,volume REAL,PRIMARY KEY(at,venue))")
    for v in archive.VENUES:
        for at,bids,asks in ((110,[[99,5]],[[100,1],[102,2]]),
                             (200,[[110,1],[108,2]],[[111,5]])):
            s.execute("INSERT INTO marks VALUES(?,?,?,?)",
                (at,v,json.dumps(dict(bids=bids,asks=asks)),2))
    s.commit()
    s.execute("PRAGMA query_only=ON")
    return r,s,d


def report(d,as_of):
    d.execute("PRAGMA query_only=ON")
    d.execute("BEGIN")
    try:
        return analysis.report(d,as_of)
    finally:
        d.rollback()
        d.execute("PRAGMA query_only=OFF")


def test_end_to_end_registered_books_and_economics():
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    assert report(d,105)["groups"][0]["pending"]==1
    archive.tick(r,s,d,120)
    archive.tick(r,s,d,210)
    assert report(d,205)["groups"][0]["neither"]==1
    result=report(d,210)
    g=result["groups"][0]
    assert g["matched_priced"]==1 and g["coinbase_better"]==1
    assert Decimal(g["means"]["coinbase"]["net_usd"])==Decimal("13.90")
    assert Decimal(g["means"]["kraken"]["net_usd"])==Decimal("12.64")
    assert Decimal(g["mean_coinbase_minus_kraken_net_usd"])==Decimal("1.26")
    assert Decimal(g["means"]["coinbase"]["cash_cost_usd"])==Decimal("203.01")
    assert not result["capital_affordability_verified"]
    assert not result["training_eligible"]
    assert r.execute("SELECT count(*) FROM intelligence_inputs").fetchone()[0]==1
    assert s.execute("SELECT count(*) FROM marks").fetchone()[0]==4


def test_depth_failure_not_zero_return():
    r,s,d=fixture()
    s.execute("PRAGMA query_only=OFF")
    s.execute("UPDATE marks SET book=? WHERE venue='kraken' AND at=110",
        (json.dumps(dict(bids=[[99,5]],asks=[[100,1]])),))
    s.commit()
    s.execute("PRAGMA query_only=ON")
    archive.tick(r,s,d,105)
    archive.tick(r,s,d,210)
    g=report(d,210)["groups"][0]
    assert g["coinbase_only"]==1 and g["matched_priced"]==0
    assert g["states"]["kraken"]["insufficient_depth"]==1
    assert g["mean_coinbase_minus_kraken_net_usd"] is None


def test_report_refuses_corrupt_mark():
    r,s,d=fixture()
    archive.tick(r,s,d,105)
    archive.tick(r,s,d,210)
    d.execute("DROP TRIGGER execution_book_marks_update")
    d.execute("UPDATE execution_book_marks SET digest='bad'")
    d.commit()
    with pytest.raises(ValueError,match="integrity"):
        report(d,210)
