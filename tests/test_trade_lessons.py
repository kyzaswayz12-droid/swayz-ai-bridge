import json
import sqlite3
from contextlib import closing

import pytest

from ops.connector_health import trade_lesson_lines
from trading.scenarios import paper_audit as audit, trade_lessons as lessons, forward_ledger as ledger


def test_costs_path_and_missing_data(tmp_path):
    with closing(ledger.database(tmp_path/"paper")) as src, closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        audit.setup(db)
        for seq, size in ((1,2),(2,20)):
            db.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (seq,0,"scope",0,60,420,"coinbase",size,10,'{"spread_bps":null}',None))
            db.execute("INSERT INTO trade_lessons(seq) VALUES(?)",(seq,))
            for action, at, side in (("enter",60,"asks"),("delay",360,"asks"),("exit",420,"bids")):
                db.execute("INSERT INTO legs VALUES(?,?,?,?,NULL,NULL)",(seq,action,at,side))
        for at, px in ((60,100),(120,90),(180,120),(360,105),(420,101)):
            book = {"bids":[[px,1],[px-1,3]],"asks":[[px+2,1],[px+3,3]]}
            if at==180:
                book["bids"]=[[px,1]]
            src.execute("INSERT INTO marks VALUES(?,?,?,?)",(at,"coinbase",json.dumps(book),1))
        audit.score(src,db,421)
        lessons.settle(src,db,421)
        assert db.execute("SELECT detail FROM trade_lessons WHERE seq=1").fetchone()[0] is None
        lessons.settle(src,db,420+lessons.GRACE)
        detail = json.loads(db.execute("SELECT detail FROM trade_lessons WHERE seq=1").fetchone()[0])
        enter = detail["enter"]
        costs = enter["attribution_bps"]
        assert costs["midpoint_move"]>0 and enter["outcome"]=="loss"
        assert all(costs[k]>0 for k in ("spread_cost","size_cost","fee_cost"))
        assert enter["net_bps"]==pytest.approx(costs["midpoint_move"]-costs["spread_cost"]-costs["size_cost"]-costs["fee_cost"])
        path = enter["observed_path"]
        assert (path["priced_minutes"],path["missing_minutes"],path["insufficient_depth_minutes"])==(4,2,1)
        assert path["best"]["at"]==360 and path["worst"]["at"]==120
        assert detail["delay"]["observed_path"]["expected_minutes"]==2
        no_fill = json.loads(db.execute("SELECT detail FROM trade_lessons WHERE seq=2").fetchone()[0])["enter"]
        assert no_fill=={"evidence":{"entry":"insufficient_depth","exit":"insufficient_depth"}}
        db.execute("UPDATE trials SET context=?",(json.dumps({"issued_forecasts":{}}),))
        lines = trade_lesson_lines(lessons.summary(src,db,9999))
        assert "1 immediate entries lost" in lines[0]
        assert "no fitted model" in lines[-1]
        saved = [tuple(row) for row in db.execute("SELECT * FROM trade_lessons ORDER BY seq")]
        lessons.settle(src,db,9999)
        assert saved==[tuple(row) for row in db.execute("SELECT * FROM trade_lessons ORDER BY seq")]


def test_frozen_forecasts_and_downside_targets(tmp_path):
    with closing(ledger.database(tmp_path/"paper")) as db:
        for seq, edge in enumerate((3.,90.),1):
            db.execute("""INSERT INTO decisions(seq,scope,event,sid,issued,entry,due,candidate,prediction)
                          VALUES(?,?,?,?,?,?,?,?,?)""",(seq,"scope",str(seq),0,seq,4,10,"m1",json.dumps(dict(candidate=[edge,2.]))))
            db.execute("INSERT INTO outcomes VALUES(?,?,?,?,?,?)",(seq,12,"complete","{}",-4,1))
        assert not lessons.forecast_review(db,11)
        buckets = lessons.forecast_review(db,12)["scope"]
        assert len(buckets)==1
        cell=next(iter(buckets.values()))
        assert cell==dict(n=1,predicted_edge_sum=3,realized_edge_sum=-5,predicted_downside_sum=2,realized_downside_sum=4)
        assert lessons.decision_forecasts(dict(candidate=None,incumbent=None,prediction='{"incumbent":[0,0]}'))=={}
