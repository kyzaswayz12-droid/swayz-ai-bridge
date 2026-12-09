import json
import sqlite3
import pytest
from trading.scenarios import intelligence_acceptance as acceptance
from trading.scenarios import intelligence_worker as worker
from trading.scenarios import intelligence_evidence as evidence


def fixture(captured=95,late=2,orphan=False):
    src=sqlite3.connect(":memory:")
    dst=sqlite3.connect(":memory:")
    src.row_factory=sqlite3.Row
    src.execute("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
        issued INTEGER,entry INTEGER,due INTEGER,event TEXT,features TEXT,plan TEXT,
        prediction TEXT,candidate TEXT,incumbent TEXT)""")
    worker.setup(dst)
    plan=json.dumps(dict(source="stage",venue="coinbase",actions={"policy":"enter"}))
    for seq in range(1,101):
        issued=100+seq*60
        entry=issued+30
        src.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (seq,41,"fixture",issued,entry,entry+600,str(seq),"{}",plan,"{}",None,None))
        if seq<=captured:
            evidence.capture(dst,src.execute("SELECT * FROM decisions WHERE seq=?",(seq,)).fetchone(),issued+1)
            if not (orphan and seq==1):
                dst.execute("INSERT INTO fast_capture_log VALUES(?,?,?,?)",(seq,issued+1,"captured",29))
        elif seq<=captured+late:
            dst.execute("INSERT INTO fast_capture_log VALUES(?,?,?,?)",(seq,entry+1,"late_or_invalid",-1))
    src.commit()
    dst.commit()
    for db in (src,dst):
        db.execute("PRAGMA query_only=ON")
    return src,dst


def test_denominator_includes_missing_decisions():
    src,dst=fixture()
    before=(list(src.iterdump()),list(dst.iterdump()))
    result=acceptance.assess(src,dst,0,100,86500)
    assert result["state"]=="capture_criteria_met"
    assert result["eligible_source_decisions"]==100
    assert result["verified_captures"]==95
    assert result["missing_admissions"]==3
    assert result["late_admissions"]==2
    assert result["capture_fraction"]==.95
    assert not result["activation_authorized"]
    assert not result["host_capacity_verified"]
    assert (list(src.iterdump()),list(dst.iterdump()))==before
    assert acceptance.assess(src,dst,0,100,10000)["state"]=="insufficient_observations"


def test_below_threshold_and_orphan():
    src,dst=fixture(captured=94)
    assert acceptance.assess(src,dst,0,100,86500)["state"]=="capture_criteria_not_met"
    src,dst=fixture(captured=100,late=0,orphan=True)
    result=acceptance.assess(src,dst,0,100,86500)
    assert result["state"]=="blocked"
    assert "evidence_mismatch" in result["blockers"]
    assert result["orphaned_or_inconsistent_inputs"]==1


def test_changed_source_and_unauthorized_cycle():
    src,dst=fixture()
    src.execute("PRAGMA query_only=OFF")
    src.execute("UPDATE decisions SET features='{}',event='changed' WHERE seq=1")
    src.commit()
    src.execute("PRAGMA query_only=ON")
    dst.execute("PRAGMA query_only=OFF")
    dst.execute("INSERT INTO intelligence_cycle VALUES(0,200,0)")
    dst.commit()
    dst.execute("PRAGMA query_only=ON")
    result=acceptance.assess(src,dst,0,100,86500)
    assert result["state"]=="blocked"
    assert set(result["blockers"])=={"evidence_mismatch","non_capture_activity_present"}
    assert result["mismatches"]==1
    src.execute("PRAGMA query_only=OFF")
    with pytest.raises(ValueError,match="query-only"):
        acceptance.assess(src,dst,0,100,86500)
