import pytest
from trading.scenarios import intelligence_models as models


def sample(seq, issued, net=10, delay=5, executable=True):
    def label(value, execution):
        return dict(net_bps=value, executable=execution)
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
                inputs=dict(scope="btc",issued=issued,due=issued+19),
                labels=dict(enter=label(net,executable),
                            delay=label(delay,None if delay is None else True)))


def mature():
    return [sample(i, (i//5+1)*86400+(i%5)*100) for i in range(140)]


def test_maturity_and_scores():
    rows=mature()
    cutoff=30*86400
    assert models.fit(rows[:120],cutoff) is None
    model=models.fit(rows,cutoff)
    assert model["dates"]==28
    assert model["forecasts"]["enter"]["execution_probability"]==1
    assert model["forecasts"]["enter"]["mean_net_bps_given_priced"]==10
    assert model["delay_minus_enter_bps_given_paired"]==-5
    assert not model["promotion_eligible"]
    assert models.fit(rows,cutoff)["model_id"]==model["model_id"]
    test=[sample(200,cutoff+100,net=-10),sample(201,cutoff+200,net=None,delay=None,executable=None)]
    result=models.evaluate(model,test)
    assert result["scores"]["enter"]["mean_net_bps_given_priced"]==dict(n=1,excluded=1,score=20)
    assert result["scores"]["enter"]["profit_probability_given_priced"]["score"]==1
    with pytest.raises(ValueError):
        models.evaluate(model,rows[:1])


def test_sparse_priced_and_overlaps():
    rows=mature()
    for row in rows[10:]:
        row["labels"]["enter"]=dict(net_bps=None,executable=False)
    model=models.fit(rows,30*86400)
    assert model["forecasts"]["enter"]["mean_net_bps_given_priced"] is None
    assert model["forecasts"]["enter"]["execution_probability"]==pytest.approx(10/140)
    assert model["delay_minus_enter_bps_given_paired"] is None
    with pytest.raises(ValueError):
        models.fit(rows+[rows[0]],30*86400)
    with pytest.raises(ValueError):
        models.fit(rows,100)
