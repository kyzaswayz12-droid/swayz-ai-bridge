import json
import sqlite3
from contextlib import closing
from unittest.mock import patch

from trading.scenarios import paper_audit as a, forward_ledger as ledger, forward_feeds
from trading.scenarios.common import catalog
from ops.connector_health import evidence_lines


def test_prospective_audit_and_health(tmp_path):
    path = tmp_path/"paper.sqlite3"
    start = ledger.AFTER_HOLDOUT + 86400
    with closing(ledger.database(path)) as src:
        forward_feeds.setup(src)
        ledger.start(src,start)
        src.commit()
        with patch.multiple(a,STATE=tmp_path,PAPER=path,ROTATION=tmp_path/"missing"):
            a.run(start)
            plan = dict(source="capture",venue="coinbase",quantity=.01,fees={"coinbase":10},
                        known_at=start,actions={"policy":"enter","comparator":"sit_out"})
            for issued,size in ((start-20,.01),(start+1,.01),(start+1,.1)):
                ledger.decide(src,sid=61,scope=["paper",size],event=str(issued),now=issued,
                              entry=start+60,due=start+420,features={"trigger":0., "spread_bps":20.},
                              plan=dict(plan,quantity=size,known_at=issued))
            for delta,px in ((60,100),(360,90),(420,110)):
                book={"asks":[[px+1,.05]],"bids":[[px,.05]]}
                src.execute("INSERT INTO marks VALUES(?,?,?,?)",(start+delta,"coinbase",json.dumps(book),.01))
            src.commit()
            a.run(start+421)
            a.run(start+422)
    report=json.loads((tmp_path/"coverage.json").read_text())
    assert report["trials"]==2 and len(report["catalogue"])==len(catalog())==100
    assert report["shadow_models"]==0
    assert next(iter(report["size_comparisons"].values()))["unpriced"]==1
    data=next(d for d in report["performance"].values() if d["n"])
    assert data["delay_bps"]>data["enter_bps"]>0 and data["missed_winners"]==1
    assert report["stress"]["partial_bid_size"]["held"] and report["stress"]["stale_quotes"]["accepted"]==0
    assert report["stress"]["simultaneous_20pct_gap"]["after"]==560
    assert any("100 named scenarios" in s for s in evidence_lines(tmp_path/"coverage.json"))
    with sqlite3.connect(tmp_path/"evidence.sqlite") as db:
        result=json.loads(db.execute("select result from trials where quantity=.01").fetchone()[0])
        assert result["net_bps"]["external_filter"]==result["net_bps"]["cash"]==0


def test_overlapping_windows_cannot_fit_shadow_early():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory=sqlite3.Row
        a.setup(db)
        result=json.dumps(dict(learned_at=1,net_bps=dict(enter=1,delay=2,cash=0)))
        for i in range(120):
            at=i*86400
            for duplicate in range(2):
                db.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (2*i+duplicate,66,"scope",at,at+60,at+600,"coinbase",.01,10,'{"trigger":1}',result))
            if i==118:
                a.train_shadows(db,at+601)
                assert db.execute("select count(*) from shadow").fetchone()[0]==0
        a.train_shadows(db,at+601)
        a.train_shadows(db,at+602)
        row=db.execute("select n,artifact from shadow").fetchone()
        assert row["n"]==120 and json.loads(row["artifact"])["actions"]["delay"]==2
        assert db.execute("select count(*) from shadow").fetchone()[0]==1
