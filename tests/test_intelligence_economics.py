import json
import sqlite3
import pytest
from trading.scenarios import intelligence_adapter as adapter
from trading.scenarios import intelligence_economics as econ
from trading.scenarios.economic_shadow import repriced_net


def test_adapter_and_chronological_labels():
    db = sqlite3.connect(":memory:")
    adapter.setup(db)
    db.executescript("""CREATE TABLE trials(seq INTEGER PRIMARY KEY,result TEXT,fee REAL);
        CREATE TABLE trade_lessons(seq INTEGER PRIMARY KEY,detail TEXT);""")
    net = repriced_net(20, 50, 50)
    lesson = {"enter":{"evidence":{"entry":"filled","exit":"filled"},
        "net_bps":net,"attribution_bps":{"midpoint_move":23,
        "spread_cost":2,"size_cost":1,"fee_cost":20-net}},
        "delay":{"evidence":{"entry":"insufficient_depth","exit":"filled"}}}
    for seq, issued in enumerate((100, 110, 300, 500), 1):
        d = dict(seq=seq,sid=59,scope="btc",issued=issued,entry=issued+10,
                 due=issued+100,event="test",features="{}",plan="{}",
                 prediction="{}",candidate=None,incumbent=None)
        adapter.observe_decision(db,d,issued+1 if seq!=4 else issued+10)
        db.execute("INSERT INTO trials VALUES(?,?,?)",(seq,json.dumps(
            {"learned_at":issued+100,"net_bps":{"enter":net,"delay":None}}),50))
        db.execute("INSERT INTO trade_lessons VALUES(?,?)",(seq,json.dumps(lesson)))
        adapter.observe_settlements(db,issued+101)
    adapter.observe_settlements(db,700)
    report=adapter.report(db,700)
    assert report["admissions"]=={"captured":3,"outside_pre_entry_window":1}
    assert report["settled"]==3 and report["pending"]==0
    assert report["outcomes"]["delay"]["unpriced"]==3
    split=econ.chronological_split(db,250,700,10)["btc"]
    assert [r["seq"] for r in split["train"]]==[1]
    assert [r["seq"] for r in split["test"]]==[3]
    label=split["train"][0]["labels"]["enter"]
    assert label["gross_bps"]==pytest.approx(20)
    assert label["breakeven_equal_side_fee_bps"]==pytest.approx(20/2.002)
    assert split["test"][0]["labels"]["delay"]["executable"] is False
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT OR REPLACE INTO intelligence_inputs SELECT * FROM intelligence_inputs WHERE seq=1")


def test_missing_evidence_is_not_zero_return():
    label=econ.economic_label(dict(net_bps=None,attribution_bps=None,
        outcome="unpriced",execution={"entry":"missing_book","exit":"filled"}),50)
    assert label["executable"] is None and label["net_bps"] is None


def test_unreconciled_fee_rejected():
    with pytest.raises(ValueError):
        econ.economic_label(dict(net_bps=10,outcome="win",
            execution={"entry":"filled","exit":"filled"},
            attribution_bps={"fee_cost":0,"spread_cost":0,"size_cost":0}),50)
