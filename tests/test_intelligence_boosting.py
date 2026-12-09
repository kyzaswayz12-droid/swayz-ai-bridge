import pytest
from trading.scenarios import intelligence_ml as ml
from trading.scenarios import intelligence_forest as forest
from trading.scenarios import intelligence_boosting as boost


def sample(seq, issued, x, missing=False):
    net=20 if abs(x)>1 else -20
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
        inputs=dict(scope="btc",issued=issued,due=issued+19,
                    features={} if missing else {"spread_bps":x+3}),
        labels={a:dict(net_bps=net,executable=True) for a in ("enter","delay")})


def test_boosting_and_matched_comparison():
    rows=[sample(d*10+i,d*86400+i*100,(-2,-.5,.5,2)[i%4])
          for d in range(1,29) for i in range(10)]
    cutoff=30*86400
    trees=forest.fit(rows,cutoff,ml.fit(rows,cutoff))
    model=boost.fit(rows,cutoff,trees)
    assert model["model_id"]==boost.fit(rows,cutoff,trees)["model_id"]
    test=[sample(500+i,cutoff+100+i*100,x) for i,x in enumerate((-2,-.5,.5,2))]
    test.append(sample(505,cutoff+600,2,missing=True))
    result=boost.evaluate(model,test)
    scores=result["scores"]["enter"]["mean_net_bps_given_priced"]
    assert scores["n"]==4 and scores["excluded"]==1
    assert scores["boosting"]<scores["baseline"]
    assert scores["ensemble"] is not None
    probability=result["scores"]["enter"]["profit_probability_given_priced"]
    assert 0<=probability["boosting"]<=1
    assert not result["promotion_eligible"]
    assert boost.evaluate(model,[])["scores"]["enter"]["mean_net_bps_given_priced"]["boosting"] is None
    with pytest.raises(ValueError):
        boost.evaluate(model,rows[:1])
    with pytest.raises(ValueError):
        boost.fit(rows,cutoff,dict(trees,baseline_id="wrong"))
