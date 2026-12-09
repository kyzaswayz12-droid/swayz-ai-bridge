import json
import sqlite3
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
