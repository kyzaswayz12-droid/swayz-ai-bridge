import json
from contextlib import closing

from trading.scenarios import forward_ledger as ledger, forward_stage as stage
from trading.scenarios import monthly_screen as ms, input_audit as audit


def test_native_and_historical_stage_evidence(tmp_path):
    with closing(ledger.database(tmp_path/"source")) as src, closing(ledger.database(tmp_path/"audit")) as db:
        audit.setup(db)
        for seq, sid, size in ((1,41,2.),(2,49,.1),(3,55,.1),(4,41,.1)):
            plan=dict(source="stage",venue="kraken",quantity=size,fees={"kraken":10,"coinbase":10})
            src.execute("INSERT INTO decisions(seq,sid,issued,entry,due,plan) VALUES(?,?,?,?,?,?)",
                        (seq,sid,90,120,300,json.dumps(plan)))
        src.execute("UPDATE decisions SET prediction=?", (json.dumps({"choice":"policy"}),))
        book=json.dumps({"bids":[["100","1"]],"asks":[["101","1"]]})
        for at in (120,180,240,300):
            src.execute("INSERT INTO marks VALUES(?, 'kraken',?,1)",(at,book))
        src.execute("INSERT INTO unavailable VALUES(120,'coinbase','missing_trade_coverage')")
        stage.settle(src,7600)
        missing=json.loads(src.execute("SELECT detail FROM outcomes WHERE seq=3").fetchone()[0])
        assert {"venue":"coinbase","at":120,"input":"book","cause":"missing_trade_coverage"} in missing["inputs"]
        src.execute("UPDATE outcomes SET detail=? WHERE seq=1",(json.dumps({"reason":audit.GENERIC}),))
        assert src.execute("SELECT status FROM outcomes WHERE seq=4").fetchone()[0]=="complete"
        audit.inspect_failures(src,db,7600)
        audit.inspect_failures(src,db,7900)
        report=audit.summary(db)
        assert report["provenance"]=={"reconstructed":1,"at_settlement":2}
        assert report["outcomes"]=={"depth":1,"coverage":2}
        assert report["inputs"]["kraken/asks/insufficient_visible_depth"]==1
        assert report["inputs"]["kraken/signed_flow/unrecorded"]==1
        db.execute("DELETE FROM stage_inputs WHERE seq=1")
        audit.inspect_failures(src,db,200000)
        assert audit.summary(db)["provenance"]["outside_retention"]==1


def test_matchable_windows_lost_to_block_veto():
    def row(seq,arm,block,complete=True):
        start=block*14*ms.DAY+seq*120
        return dict(seq=seq,issued=start,entry=start+60,due=start+120,
                    plan=json.dumps(dict(arm=arm,match_regime=[1,1])),
                    status="complete" if complete else "incomplete",
                    detail='{"gross_policy":1,"gross_control":0}')
    rows=[row(1,"signal",2),row(2,"control",2),row(3,"control",2,False),
          row(4,"signal",3),row(5,"control",3),row(6,"signal",4)]
    rows.insert(1,dict(rows[0],seq=9))
    impact=ms.block_impact(*ms.matching_groups(rows))
    report=ms.matched(rows,42)
    assert impact==report["block_impact"]==dict(excluded=1,retained=1,flagged_blocks=1)
    assert report["signal_ids"]==[4]
