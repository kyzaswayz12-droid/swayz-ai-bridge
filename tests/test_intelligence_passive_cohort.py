from decimal import Decimal
import pytest
from trading.scenarios import intelligence_passive_cohort as passive


def item(identity,quantity,terminal_status="cancelled",mid="110",population="synthetic"):
    key=dict(venue="kraken",pair="BTC-USD",population=population,order_id=identity)
    order=dict(key,issued_at=100,observed_at=100,side="buy",quantity="2",
        arrival_midpoint="100",deadline_at=160,strategy="post_only",
        strategy_evidence_ref="strategy",evidence_ref="order")
    fills=[] if not quantity else [dict(key,fill_id=identity+"-fill",at=110,observed_at=111,
        quantity=str(quantity),price="100",fee_quote="0",liquidity="maker",evidence_ref="fill")]
    terminal=None if terminal_status is None else dict(key,at=150,observed_at=151,
        status=terminal_status,evidence_ref="terminal")
    mark=dict(venue="kraken",pair="BTC-USD",population=population,at=160,
        observed_at=161,midpoint=mid,evidence_ref="mark")
    return dict(order=order,fills=fills,terminal=terminal,deadline_mark=mark)


def test_cohort_retains_missed_and_pending_orders():
    rows=[item("full",2,"filled"),item("partial",1),item("unfilled",0),item("pending",0,None)]
    g=passive.cohort(rows,200)["groups"][0]
    assert (g["attempts"],g["terminal"],g["pending"])==(4,3,1)
    assert (g["full"],g["partial"],g["unfilled"])==(1,1,1)
    assert g["terminal_any_fill_fraction"]==2/3
    assert g["any_fill_fraction_bounds"]==[.5,.75]
    assert Decimal(g["observed_quantity_fill_fraction"])==Decimal(".375")
    assert g["opportunity_priced"]==3
    assert Decimal(g["mean_priced_shortfall_bps"])==500


def test_missing_deadline_mark_not_zero_cost():
    row=item("miss",0)
    row["deadline_mark"]=None
    g=passive.cohort([row],200)["groups"][0]
    assert g["unfilled"]==1
    assert g["opportunity_priced"]==0
    assert g["mean_priced_shortfall_bps"] is None


def test_future_terminal_and_population_separation():
    rows=[item("a",1),item("a",1,population="paper")]
    result=passive.cohort(rows,120)
    assert len(result["groups"])==2
    assert all(g["pending"]==1 for g in result["groups"])
    assert not result["training_eligible"]
    assert not result["portfolio_pnl"]


def test_invalid_taker_or_duplicate_order():
    row=item("a",1)
    with pytest.raises(ValueError,match="duplicate order"):
        passive.cohort([row,row],200)
    row["fills"][0]["liquidity"]="taker"
    with pytest.raises(ValueError,match="taker"):
        passive.cohort([row],200)
