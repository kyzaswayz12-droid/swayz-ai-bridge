import pytest
from trading.scenarios import intelligence_decision as decision
from trading.scenarios import intelligence_ml as ml


def row(seq, issued, enter, delay):
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
                inputs=dict(scope="btc",issued=issued,due=issued+19,features={"spread_bps":1}),
                labels={"enter":{"net_bps":enter},"delay":{"net_bps":delay}})


def test_shadow_choices_and_missing_outcomes(monkeypatch):
    model=dict(model_id="fixture",scope="btc",cutoff=100)
    rows=[row(1,200,12,3),row(2,300,None,8),row(3,400,-10,2)]
    def forecast(model,r,action,name):
        if r["seq"]==3:
            return None
        values=dict(zip(ml.TARGETS,(.9,.7,15 if action=="enter" else 9,2)))
        return dict.fromkeys(decision.METHODS,values[name])
    monkeypatch.setattr(decision,"forecast",forecast)
    assert decision.choose(model,rows[0])["action"]=="enter"
    assert decision.choose(model,rows[2])["action"]=="cash"
    report=decision.evaluate(model,rows)
    assert report["decisions"]=={"enter":2,"delay":0,"cash":1}
    assert report["outcomes"]=={"win":1,"loss":0,"flat":1,"unpriced":1}
    assert report["matched_all_actions_n"]==2
    assert report["matched_mean_bps"]=={"chosen":6,"enter":1,"delay":2.5,"cash":0}
    assert not report["promotion_eligible"]
    assert not report["prospective_receipts"]
    with pytest.raises(ValueError):
        decision.choose(model,row(4,100,1,1))
    with pytest.raises(ValueError):
        decision.evaluate(model,rows+[rows[0]])


def test_model_disagreement_and_downside(monkeypatch):
    model=dict(model_id="fixture",scope="btc",cutoff=100)
    def forecast(model,r,action,name):
        values=dict(zip(ml.TARGETS,(.9,.7,15,2)))
        result=dict.fromkeys(decision.METHODS,values[name])
        if action=="enter" and name==ml.TARGETS[2]:
            result["forest"]=-5
        if action=="delay" and name==ml.TARGETS[3]:
            result["forest"]=20
        return result
    monkeypatch.setattr(decision,"forecast",forecast)
    choice=decision.choose(model,row(1,200,20,20))
    assert choice["action"]=="cash"
    assert choice["reasons"]=={"enter":"net_return_or_disagreement","delay":"downside"}
