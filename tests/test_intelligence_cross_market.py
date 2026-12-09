import pytest
from trading.scenarios import intelligence_cross_market as cross


def sample(seq, issued, sid, trigger, net):
    return dict(seq=seq, captured_at=issued+1, observed_at=issued+20,
        inputs=dict(sid=sid, scope="shared", issued=issued, due=issued+19,
                    plan={"known_at":issued-1},
                    features={"trigger":trigger,"external_move":.004,"btc_move":0.}),
        labels={a:dict(net_bps=net, executable=True) for a in ("enter","delay")})


def test_cross_source_isolation_and_matched_scores():
    rows=[]
    for day in range(1,29):
        for i in range(20):
            sid=61 if i<10 else 66
            flag=i%2
            net=(10 if flag else -10) if sid==61 else (-20 if flag else 20)
            rows.append(sample(day*100+i,day*86400+i*100,sid,flag,net))
    cutoff=30*86400
    model=cross.fit(rows,cutoff)
    assert set(model["topics"])=={"QQQ.hourly","ETH-USD.hourly"}
    assert model["topics"]["QQQ.hourly"]["specialists"]["1"]["forecasts"]["enter"]["mean_net_bps_given_priced"]==10
    assert model["topics"]["ETH-USD.hourly"]["specialists"]["1"]["forecasts"]["enter"]["mean_net_bps_given_priced"]==-20
    test=[sample(5000,cutoff+100,61,1,10),sample(5001,cutoff+200,66,1,-20),
          sample(5002,cutoff+300,99,1,1)]
    result=cross.evaluate(model,test)
    assert result["unmatched_n"]==1
    q=result["comparisons"]["QQQ.hourly:1"]
    assert q["challenger"]["scores"]["enter"]["mean_net_bps_given_priced"]["score"]==0
    assert q["baseline"]["scores"]["enter"]["mean_net_bps_given_priced"]["score"]==10
    assert not result["promotion_eligible"]
    with pytest.raises(ValueError):
        cross.evaluate(model,rows[:1])


def test_reject_missing_or_future_signal():
    row=sample(1,100,61,1,10)["inputs"]
    assert cross.signal(row)==("QQQ.hourly","1")
    row["plan"]["known_at"]=101
    assert cross.signal(row) is None
    row["plan"]["known_at"]=99
    row["features"]["external_move"]=float("nan")
    assert cross.signal(row) is None
    row["features"]["external_move"]=.004
    del row["features"]["trigger"]
    assert cross.signal(row) is None
