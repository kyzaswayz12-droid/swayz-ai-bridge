import pytest
from trading.scenarios import intelligence_reliability as rel


def row(seq,issued):
    return dict(seq=seq,observed_at=issued+20,captured_at=issued+1,
                inputs=dict(issued=issued,due=issued+19,features={"spread_bps":1}),
                labels={"enter":{"net_bps":1,"executable":True}})


def test_periods_and_review_floors():
    rows=[row(i,100+i*100) for i in range(240)]
    early,recent=rel.periods(rows)
    assert not set(r["seq"] for r in early)&set(r["seq"] for r in recent)
    assert not rel.maturity(rows,240)
    mature=[row(i,(i//4)*86400+(i%4)*100) for i in range(240)]
    assert rel.maturity(mature,240)
    assert not rel.maturity(mature,199)
    with pytest.raises(ValueError):
        rel.periods(rows+[rows[0]])


def test_deterioration_relative_to_baseline(monkeypatch):
    rows=[row(i,100+i*100) for i in range(240)]
    name="mean_net_bps_given_priced"
    model=dict(model_id="fixture",boosting={"models":{"enter":{name:{
        "linear":{"keys":["spread_bps"]}}}}})
    def evaluate(model,subset):
        score=5 if len(subset)==240 else 2 if subset[0]["seq"]==0 else 8
        values=dict(n=len(subset),excluded=0,metric="mae_bps",baseline=5,
                    **dict.fromkeys(rel.METHODS,score))
        return {"scores":{"enter":{name:values}}}
    monkeypatch.setattr(rel.boosting,"evaluate",evaluate)
    report=rel.review(model,rows)
    result=report["targets"]["enter"][name]
    assert not result["review_floor_met"]
    assert result["models"]["linear"]["recent_relative_error_change"]==6
    assert result["models"]["linear"]["deteriorating_relative_to_baseline"]
    assert not report["automatic_selection"]
    assert not report["promotion_eligible"]
    assert rel.review({},rows)["state"]=="no_common_challenger"
