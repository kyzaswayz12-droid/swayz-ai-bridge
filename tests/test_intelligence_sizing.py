import pytest
from trading.scenarios import intelligence_sizing as sizing


def sample(seq, quantity, net, *, issued=100, event="fixture", fee=50,
           depth=False, size_cost=1):
    label=dict(net_bps=net, executable=False if depth else True if net is not None else None,
               costs={"size_cost":size_cost} if net is not None else None)
    return dict(seq=seq,fee_bps=fee,inputs=dict(sid=59,event=event,
        issued=issued,entry=issued+20,due=issued+620,
        plan={"venue":"coinbase","quantity":quantity},features={"spread_bps":2}),
        labels={a:label for a in ("enter","delay")})


def test_matched_sizes_and_costs(monkeypatch):
    samples=[sample(1,.001,20),sample(2,.01,10,size_cost=11),
             sample(3,.1,None,depth=True),
             sample(4,.001,15,issued=1000,event="second"),
             sample(5,.01,None,issued=1000,event="second",depth=True),
             sample(6,.1,30,issued=1000,event="different"),
             sample(7,.1,30,fee=60)]
    monkeypatch.setattr(sizing,"rows",lambda db,at:iter(samples))
    report=sizing.study(None,2000)
    assert len(report["groups"])==4
    small=report["groups"]['[59,"coinbase",600,50,0.001,0.01,"enter"]']
    assert small["matched"]==2
    assert small["both_priced"]==1
    assert small["small_only_priced"]==1
    assert small["large_depth_failure"]==1
    assert small["mean_large_minus_small_net_bps"]==-10
    assert small["mean_additional_size_cost_bps"]==10
    assert not report["promotion_eligible"]
    assert not report["capital_allocation"]


def test_ambiguous_or_invalid_sizes(monkeypatch):
    samples=[sample(1,.001,20),sample(2,.001,20),sample(3,.01,10),
             sample(4,0,10)]
    monkeypatch.setattr(sizing,"rows",lambda db,at:iter(samples))
    report=sizing.study(None,2000)
    assert report["ambiguous_groups"]==1
    assert report["excluded_inputs"]==1
    assert report["groups"]=={}
