import pytest
from trading.scenarios import intelligence_ml as ml


def sample(seq, issued, x, missing=False):
    net=10*x
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
                inputs=dict(scope="btc",issued=issued,due=issued+19,
                    features={} if missing else {"spread_bps":x+2}),
                labels={a:dict(net_bps=net,executable=True) for a in ("enter","delay")})


def test_fixed_challengers_and_matched_evaluation():
    rows=[sample(d*10+i,d*86400+i*100,(-1 if i%2 else 1))
          for d in range(1,29) for i in range(10)]
    cutoff=30*86400
    assert ml.fit(rows[:120],cutoff) is None
    model=ml.fit(rows,cutoff)
    assert model["models"]["enter"]["execution_probability"] is None
    assert model["models"]["enter"]["profit_probability_given_priced"]["kind"]=="logistic"
    assert model["models"]["enter"]["mean_net_bps_given_priced"]["kind"]=="ridge"
    test=[sample(500,cutoff+100,1),sample(501,cutoff+200,-1),
          sample(502,cutoff+300,1,missing=True)]
    scores=ml.evaluate(model,test)["scores"]["enter"]
    for target in ("profit_probability_given_priced","mean_net_bps_given_priced"):
        assert scores[target]["n"]==2
        assert scores[target]["excluded"]==1
        assert scores[target]["challenger"]<scores[target]["baseline"]
    assert not model["promotion_eligible"]
    with pytest.raises(ValueError):
        ml.evaluate(model,rows[:1])


def test_no_features_no_model():
    rows=[sample(d*10+i,d*86400+i*100,1,missing=True)
          for d in range(1,29) for i in range(10)]
    model=ml.fit(rows,30*86400)
    assert all(x is None for x in model["models"]["enter"].values())
