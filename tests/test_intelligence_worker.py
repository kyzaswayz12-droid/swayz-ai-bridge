import json
import sqlite3
import pytest
from trading.scenarios import intelligence_worker as worker
from trading.scenarios import intelligence_evidence as evidence


def test_independent_capture_receipt_and_daily_cycle(monkeypatch):
    src=sqlite3.connect(":memory:")
    src.row_factory=sqlite3.Row
    src.execute("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,sid INTEGER,scope TEXT,
        issued INTEGER,entry INTEGER,due INTEGER,event TEXT,features TEXT,plan TEXT,
        prediction TEXT,candidate TEXT,incumbent TEXT)""")
    src.execute("PRAGMA query_only=ON")
    dst=sqlite3.connect(":memory:")
    assert worker.capture_tick(src,dst,clock=lambda:100,choices=True)["state"]=="armed"
    src.execute("PRAGMA query_only=OFF")
    plan=dict(source="stage",venue="coinbase",actions={"policy":"enter"})
    src.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (1,41,"scope",110,180,780,"event","{}",json.dumps(plan),"{}",None,None))
    src.commit()
    src.execute("PRAGMA query_only=ON")
    assert worker.capture_tick(src,dst,clock=lambda:120,choices=True)["captured"]==1
    receipt=json.loads(dst.execute("SELECT payload FROM intelligence_receipts").fetchone()[0])
    assert receipt["choice"]["action"]=="cash"
    assert receipt["model_id"] is None
    assert worker.status(dst,120)["pending"]==1
    assert worker.train_tick(dst,clock=lambda:200)["created"]==0
    assert worker.train_tick(dst,clock=lambda:201)["state"]=="already_attempted"


def test_publication_clock_blocks_unpublished_model():
    import hashlib
    from trading.scenarios import intelligence_receipts as receipts
    dst=sqlite3.connect(":memory:")
    worker.setup(dst)
    model=dict(scope="scope",cutoff=90)
    model["model_id"]=hashlib.sha256(evidence.canonical(model).encode()).hexdigest()
    dst.execute("INSERT INTO intelligence_models VALUES(?,?,?,?)",
        (model["model_id"],"scope",90,evidence.canonical(model)))
    dst.execute("INSERT INTO intelligence_publications VALUES(?,?)",(model["model_id"],115))
    assert evidence.capture(dst,dict(seq=1,sid=41,scope="scope",issued=110,entry=180,
        due=780,event="fixture",features="{}",plan="{}",prediction="{}",candidate=None,incumbent=None),120)
    assert receipts.record(dst,1,clock=lambda:121,require_publication=True)
    receipt=json.loads(dst.execute("SELECT payload FROM intelligence_receipts").fetchone()[0])
    assert receipt["model_id"] is None


def test_snapshot_resource_limit_and_cleanup(tmp_path,monkeypatch):
    dst=sqlite3.connect(":memory:")
    worker.setup(dst)
    monkeypatch.setattr(worker,"MAX_SNAPSHOT_BYTES",1)
    assert worker.train_tick(dst,clock=lambda:200,snapshot_dir=tmp_path)["state"]=="snapshot_size_limit"
    assert dst.execute("SELECT count(*) FROM intelligence_cycle").fetchone()[0]==0
    monkeypatch.setattr(worker,"MAX_SNAPSHOT_BYTES",256*1024*1024)
    monkeypatch.setattr(worker,"MIN_FREE_BYTES",0)
    assert worker.train_tick(dst,clock=lambda:200,snapshot_dir=tmp_path)["state"]=="completed"
    assert list(tmp_path.iterdir())==[]


def test_publications_append_only():
    import hashlib
    dst=sqlite3.connect(":memory:")
    worker.setup(dst)
    model=dict(scope="scope",cutoff=90)
    model["model_id"]=hashlib.sha256(evidence.canonical(model).encode()).hexdigest()
    identity=model["model_id"]
    dst.execute("INSERT INTO intelligence_models VALUES(?,?,?,?)",
        (identity,"scope",90,evidence.canonical(model)))
    with pytest.raises(sqlite3.IntegrityError):
        dst.execute("INSERT INTO intelligence_publications VALUES(?,?)",(identity,89))
    with pytest.raises(sqlite3.IntegrityError):
        dst.execute("INSERT INTO intelligence_publications VALUES(?,?)",("missing",100))
    dst.execute("INSERT INTO intelligence_publications VALUES(?,?)",(identity,100))
    for sql in ("UPDATE intelligence_publications SET published_at=90",
                "DELETE FROM intelligence_publications",
                "INSERT OR REPLACE INTO intelligence_publications SELECT * FROM intelligence_publications"):
        with pytest.raises(sqlite3.IntegrityError):
            dst.execute(sql)


def test_latched_fault_blocks_training_before_fit(monkeypatch):
    dst=sqlite3.connect(":memory:")
    worker.setup(dst)
    dst.execute("INSERT INTO fast_capture_fault VALUES(1,'source_anchor_changed')")
    dst.commit()
    def unexpected(*args,**kwargs):
        raise AssertionError("must not fit after fault")
    monkeypatch.setattr(worker.registry,"refit",unexpected)
    assert worker.train_tick(dst,clock=lambda:200)==dict(
        state="source_fault",fault="source_anchor_changed",created=0)
    assert dst.execute("SELECT count(*) FROM intelligence_cycle").fetchone()[0]==0


def test_fault_during_fit_blocks_publication(tmp_path,monkeypatch):
    import hashlib
    dst=sqlite3.connect(":memory:")
    worker.setup(dst)
    def fit(copy,now):
        model=dict(scope="fixture",cutoff=now)
        model["model_id"]=hashlib.sha256(evidence.canonical(model).encode()).hexdigest()
        identity=model["model_id"]
        copy.execute("INSERT INTO intelligence_models VALUES(?,?,?,?)",
            (identity,"fixture",now,evidence.canonical(model)))
        # Simulate the capture worker detecting a source fault during fitting.
        dst.execute("INSERT INTO fast_capture_fault VALUES(1,'source_highwater_regressed')")
        dst.commit()
        return [identity]
    monkeypatch.setattr(worker.registry,"refit",fit)
    monkeypatch.setattr(worker,"MIN_FREE_BYTES",0)
    result=worker.train_tick(dst,clock=lambda:200,snapshot_dir=tmp_path)
    assert result==dict(state="source_fault",fault="source_highwater_regressed",created=0)
    for table in ("intelligence_models","intelligence_publications","intelligence_cycle"):
        assert dst.execute("SELECT count(*) FROM "+table).fetchone()[0]==0
    assert list(tmp_path.iterdir())==[]
