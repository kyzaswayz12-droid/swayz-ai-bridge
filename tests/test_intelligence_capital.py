import pytest
from decimal import Decimal
from trading.scenarios import intelligence_capital as cap


def request(seq, at, cost=100, net=100, observed=None, action="enter"):
    return dict(seq=seq,decision_at=at,entry_at=at+10,due_at=at+50,
                entry_cash_cost=cost,cost_known_at=at,net_bps=net,action=action,
                outcome_observed_at=at+60 if observed is None else observed)


def test_capital_reservation_and_realized_drawdown():
    rows=[request(1,100,net=-1000),request(2,140),
          request(3,160,cost=600),request(4,170,cost=100,net=200),
          request(5,240,action="cash")]
    report=cap.replay(rows,300,1000,.5)
    assert report["counts"]["accepted"]==2
    assert report["counts"]["overlap"]==1
    assert report["counts"]["capital_limit"]==1
    assert report["counts"]["settled"]==2
    assert Decimal(report["complete_equity"])==992
    assert Decimal(report["settled_cost_basis_drawdown_pct"])==1
    assert not report["mark_to_market"]
    assert not report["promotion_eligible"]


def test_unknown_exit_never_releases_cash():
    rows=[request(1,100,net=None),request(2,200)]
    result=cap.replay(rows,300,1000,.5)
    assert result["counts"]["unpriced_exit"]==1
    assert result["counts"]["overlap"]==1
    assert Decimal(result["available_cash"])==900
    assert Decimal(result["encumbered_cost"])==100
    assert result["complete_equity"] is None
    pending=cap.replay(rows,130,1000,.5)
    assert pending["counts"]["pending"]==1
    assert pending["counts"]["unpriced_exit"]==0


def test_future_cost_duplicate_and_invalid_loss_rejected():
    row=request(1,100)
    with pytest.raises(ValueError,match="unavailable at decision"):
        cap.replay([dict(row,cost_known_at=111)],300,1000,.5)
    with pytest.raises(ValueError,match="duplicate"):
        cap.replay([row,row],300,1000,.5)
    with pytest.raises(ValueError,match="loss exceeds"):
        cap.replay([dict(row,net_bps=-10001)],300,1000,.5)
    assert cap.replay([dict(row,entry_cash_cost=None)],300,1000,.5)["counts"]["unpriced_entry"]==1
