import pytest
from trading.scenarios import intelligence_ml as ml
from trading.scenarios import intelligence_forest as forest


def sample(seq, issued, x, missing=False):
    net=20 if abs(x)>1 else -20
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
        inputs=dict(scope="btc",issued=issued,due=issued+19,
                    features={} if missing else {"spread_bps":x+3}),
        labels={a:dict(net_bps=net,executable=True) for a in ("enter","delay")})


def test_nonlinear_models_and_matched_ensemble():
    rows=[sample(d*10+i,d*86400+i*100,(-2,-.5,.5,2)[i%4])
          for d in range(1,29) for i in range(10)]
    cutoff=30*86400
    linear=ml.fit(rows,cutoff)
    model=forest.fit(rows,cutoff,linear)
    assert model["model_id"]==forest.fit(rows,cutoff,linear)["model_id"]
    assert len(model["models"]["enter"]["mean_net_bps_given_priced"]["trees"])==forest.TREES
    test=[sample(500+i,cutoff+100+i*100,x) for i,x in enumerate((-2,-.5,.5,2))]
    test.append(sample(505,cutoff+600,2,missing=True))
    result=forest.evaluate(model,test)
    scores=result["scores"]["enter"]["mean_net_bps_given_priced"]
    assert scores["n"]==4 and scores["excluded"]==1
    assert scores["forest"]<scores["baseline"]
    assert scores["equal_weight_ensemble"] is not None
    assert not result["promotion_eligible"]
    with pytest.raises(ValueError):
        forest.evaluate(model,rows[:1])
    altered=dict(linear,baseline_id="wrong")
    with pytest.raises(ValueError):
        forest.fit(rows,cutoff,altered)


def test_empty_evaluation():
    rows=[sample(d*10+i,d*86400+i*100,(-2,-.5,.5,2)[i%4])
          for d in range(1,29) for i in range(10)]
    cutoff=30*86400
    model=forest.fit(rows,cutoff,ml.fit(rows,cutoff))
    score=forest.evaluate(model,[])["scores"]["enter"]["mean_net_bps_given_priced"]
    assert score["n"]==0 and score["forest"] is None
