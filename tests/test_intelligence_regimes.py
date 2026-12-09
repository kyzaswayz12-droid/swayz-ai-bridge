import sqlite3
import pytest
from trading.scenarios import intelligence_regimes as regimes
from trading.scenarios import intelligence_registry as registry
from trading.scenarios.intelligence_evidence import canonical


def sample(seq, issued, flag, net):
    return dict(seq=seq,captured_at=issued+1,observed_at=issued+20,
                inputs=dict(scope="btc",issued=issued,due=issued+19,
                            plan={"match_regime":flag}),
                labels={a:dict(net_bps=net,executable=True) for a in ("enter","delay")})


def samples():
    return [sample(day*10+i,day*86400+i*100,[int(i<5),0],10 if i<5 else -10)
            for day in range(1,29) for i in range(10)]


def test_regime_challenger():
    cutoff=30*86400
    model=regimes.fit(samples(),cutoff)
    assert set(model["specialists"])=={"0:0","1:0"}
    assert model["baseline"]["forecasts"]["enter"]["mean_net_bps_given_priced"]==0
    rows=[sample(400,cutoff+100,[1,0],10),sample(401,cutoff+200,None,0)]
    result=regimes.evaluate(model,rows)
    scores=result["comparisons"]["1:0"]
    assert scores["challenger"]["scores"]["enter"]["mean_net_bps_given_priced"]["score"]==0
    assert scores["baseline"]["scores"]["enter"]["mean_net_bps_given_priced"]["score"]==10
    assert result["unmatched_n"]==1
    assert regimes.regime({"plan":{"match_regime":[1,2]}}) is None


def test_registry_refit_and_integrity(monkeypatch):
    db=sqlite3.connect(":memory:")
    rows=samples()
    cutoff=30*86400
    monkeypatch.setattr(registry,"chronological_split",lambda *args:{"btc":{"train":rows,"test":[]}})
    created=registry.refit(db,cutoff)
    assert len(created)==1
    assert registry.refit(db,cutoff+100)==[]
    assert registry.refit(db,cutoff+86400)==[]
    raw=db.execute("SELECT artifact FROM intelligence_models").fetchone()[0]
    assert registry.load(raw)["model_id"]==created[0]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE intelligence_models SET cutoff=0")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT OR REPLACE INTO intelligence_models SELECT * FROM intelligence_models")
    with pytest.raises(ValueError):
        registry.load(raw.replace("registered-regime-v1","tampered"))
    assert len(registry.review(db,cutoff+86400))==1
