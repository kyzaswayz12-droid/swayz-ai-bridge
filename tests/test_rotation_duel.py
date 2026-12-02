import json
import sqlite3

import pytest

from trading.scenarios import forward_rotation as rotation, rotation_duel as duel
from ops.connector_health import research_lines


@pytest.fixture
def stores():
    src, db = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    src.execute("CREATE TABLE rotation(slot INTEGER PRIMARY KEY,report TEXT)")
    duel.setup(db)
    try:
        yield src,db
    finally:
        src.close()
        db.close()


def capture(src, slot, px=100., size=500., forecasts=None):
    at = slot*3600+240
    books = {s:[px,px,size,size,at] for s in ("BTC","SPY")}
    snap = dict(observed_at=at, books=books, mid={s:px for s in books},
                forecast=forecasts if forecasts is not None else {"BTC":.03,"SPY":.002},
                regime={s:"up" for s in books})
    src.execute("INSERT INTO rotation VALUES(?,?)",(slot,json.dumps(snap)))
    return at


@pytest.mark.parametrize("mark,metric", [(110.,"missed_winners"),(90.,"avoided_losses")])
def test_forward_fill_and_same_capital_counterfactual(stores,mark,metric):
    src,db = stores
    duel.register(db,100)
    at = capture(src,1)
    first = duel.observe(db,src,at+3)
    assert first["existing"]["net"] == first["cautious"]["net"] == 0
    assert first["cautious"]["decision"]["reason"]=="insufficient_independent_weeks"
    assert first["existing"]["decision"]["target"]=="BTC"
    assert first==duel.observe(db,src,at+60)
    at = capture(src,2)
    second = duel.observe(db,src,at)
    assert second["existing"]["positions"]["BTC"]==pytest.approx(1000/100.8)
    assert second["existing"]["fees"]==pytest.approx(1000/100.8*.8)
    assert second["cautious"]["fees"]==0
    assert second["skips"][metric]==0
    at = capture(src,3,mark)
    third = duel.observe(db,src,at+60)
    assert third["skips"][metric]==1
    assert third["existing"]["net"]==pytest.approx(1000*(mark/100.8-1))
    assert third["first_pair"]["valuation"]["existing"]==pytest.approx(1000*mark/100.8)
    assert third["cautious"]["net"]==0
    assert third["existing"]["max_drawdown_pct"]>=second["existing"]["max_drawdown_pct"]>0
    assert "valuation recorded" in " ".join(research_lines({"duel":third}))


def test_gap_stale_unfillable_and_no_pre_registration_decisions(stores):
    src,db = stores
    at=capture(src,12)
    assert duel.observe(db,src,at+5)["state"]=="awaiting first future quote"
    at=capture(src,13)
    assert duel.observe(db,src,at+1900)["state"]=="awaiting first future quote"
    at=capture(src,14)
    duel.observe(db,src,at)
    at=capture(src,16)
    gap=duel.observe(db,src,at)
    assert gap["existing"]["fill"]=="no_prior_decision" and gap["missed_slots"]==2
    assert gap["skips"]["unpriced"]==1
    at=capture(src,17,size=.001)
    failed=duel.observe(db,src,at)
    assert failed["existing"]["fill"]=="insufficient_ask_size"
    assert failed["existing"]["fees"]==0 and failed["skips"]["unpriced"]==2
    assert duel.observe(db,src,(failed["end_slot"]+1)*3600)["state"]=="inconclusive"
    db.execute("UPDATE rotation_duel_spec SET hash='different'")
    assert duel.observe(db,src,at)["state"]=="frozen specification changed"


def test_weekly_gate_blocks_one_lucky_week_and_accepts_steady_edge(stores):
    src,db=stores
    slot=10000
    at=capture(src,slot)
    snap=json.loads(src.execute("SELECT report FROM rotation").fetchone()[0])
    current=duel.week(at)
    def seed(values):
        db.execute("DELETE FROM rotation_duel_weeks")
        db.executemany("INSERT INTO rotation_duel_weeks VALUES('BTC','up',?,10,?)",
                       ((current-i-1,10*mean) for i,mean in enumerate(values)))
        db.execute("INSERT INTO rotation_duel_weeks VALUES('BTC','up',?,10,1000)",(current,))
    seed([0,0,0,.12])
    assert duel.choose(db,{"cash":1000},snap,True)["target"]=="cash"
    seed([.03]*4)
    assert duel.choose(db,{"cash":1000},snap,True)["target"]=="BTC"
    at=capture(src,slot+1,110.)
    duel.update_weeks(db,src,slot+1)
    samples=db.execute("SELECT SUM(n) FROM rotation_duel_weeks").fetchone()[0]
    duel.update_weeks(db,src,slot+1)
    assert samples==52==db.execute("SELECT SUM(n) FROM rotation_duel_weeks").fetchone()[0]


def test_ordinary_rotation_feeds_normal_observer(tmp_path,monkeypatch):
    from trading.scenarios import paper_audit as audit, forward_ledger as ledger, forward_feeds
    paper=tmp_path/"paper"
    source=tmp_path/"rotation"
    now=ledger.AFTER_HOLDOUT+86400
    with ledger.database(paper) as db:
        forward_feeds.setup(db)
        ledger.start(db,now)
    monkeypatch.setattr(audit,"STATE",tmp_path)
    monkeypatch.setattr(audit,"PAPER",paper)
    monkeypatch.setattr(audit,"ROTATION",source)
    with sqlite3.connect(source) as db:
        for i in range(4):
            at=now+i*3600
            rotation.tick(db,at,{"BTC":[100+i,101+i,100,100,at]}, {},
                          fees=rotation.EXPANDED_FEES,equities=rotation.EXPANDED_EQUITIES)
            audit.run(at+10)
    report=json.loads((tmp_path/"coverage.json").read_text())
    assert report["duel"]["observations"]==report["duel"]["paired_marks"]==3
    assert report["duel"]["skips"]["missed_winners"]==0
    assert report["duel"]["existing"]["decision"]["reason"]=="warming_up"
    assert report["block_preview"]["excluded"]==0


def test_eight_week_experiment_closes_once_on_terminal_mark(stores):
    src,db = stores
    duel.register(db,10)
    last_slot=duel.SPEC["hours"]
    for slot in range(1,last_slot+1):
        at=capture(src,slot,px=100+slot/100)
        with db:
            report=duel.observe(db,src,at+5)
    assert report["state"]=="finished"
    assert report["paired_marks"]==last_slot and report["missed_slots"]==0
    assert report["skips"]["avoided_losses"]>0
    assert report["difference"]==pytest.approx(report["cautious"]["net"]-report["existing"]["net"])
    assert report["existing"]["decision"] is None
    at=capture(src,last_slot+1,px=500.)
    assert duel.observe(db,src,at)==report


def test_fee_on_each_side_and_unmarked_holdings():
    cash,status,buy_fee=duel.fill({"cash":1000},"BTC",{"BTC":[99,100,100,100,1]})
    units=cash["BTC"]
    assert status=="filled" and buy_fee==pytest.approx(units*100*.008)
    books={"BTC":[110,111,100,100,2],"SPY":[200,201,100,100,2]}
    after,status,fees=duel.fill(cash,"SPY",books)
    assert status=="filled" and fees==pytest.approx(units*110*.008 + after["SPY"]*201*.001)
    assert rotation.value(after,{}) is None
