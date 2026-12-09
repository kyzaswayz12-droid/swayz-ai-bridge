from decimal import Decimal
import pytest
from trading.scenarios import intelligence_cross_venue_execution as cross


def fixture(identity="a"):
    o=dict(opportunity_id=identity,pair="BTC-USD",population="synthetic",
        fee_population="hypothetical",quantity="2",budget_usd="1000",
        decision_at=100,observed_at=101,entry_at=110,due_at=200,
        evidence_ref="registration")
    def venue(name,rate):
        def snapshot(at,bids,asks):
            return dict(venue=name,pair="BTC-USD",at=at,observed_at=at+1,
                coverage_complete=True,bids=bids,asks=asks,evidence_ref="book")
        def fee(at):
            return dict(venue=name,pair="BTC-USD",observed_at=at-1,
                provenance="hypothetical",taker_bps=rate,evidence_ref="fee")
        return dict(balance=dict(venue=name,currency="USD",amount="1000",
            observed_at=99,evidence_ref="balance"),
            entry_book=snapshot(110,[[99,5]],[[100,1],[102,2]]),
            exit_book=snapshot(200,[[110,1],[108,2]],[[111,5]]),
            entry_fee=fee(110),exit_fee=fee(200))
    o["venues"]={"coinbase":venue("coinbase",50),"kraken":venue("kraken",80)}
    return o


def test_depth_fee_and_midpoint_reconcile():
    o=fixture()
    r=cross.evaluate(o,"coinbase",210,3600)
    assert Decimal(r["entry_vwap"])==101
    assert Decimal(r["exit_vwap"])==109
    assert Decimal(r["fee_cost_usd"])==Decimal("2.10")
    assert Decimal(r["net_usd"])==Decimal("13.90")
    assert Decimal(r["midpoint_move_usd"])-sum(Decimal(r[k]) for k in
        ("spread_cost_usd","depth_cost_usd","fee_cost_usd"))==Decimal(r["net_usd"])
    g=cross.compare([o],210)["groups"][0]
    assert g["matched"]==1 and g["coinbase_better"]==1
    assert Decimal(g["mean_coinbase_minus_kraken_bps"])==Decimal("12.6")


def test_missing_depth_fee_and_capital_retained():
    a,b,c=fixture("a"),fixture("b"),fixture("c")
    a["venues"]["kraken"]["entry_book"]["asks"]=[[100,1]]
    b["venues"]["coinbase"]["entry_fee"]=None
    c["venues"]["kraken"]["balance"]["amount"]="999"
    c["venues"]["coinbase"]["exit_book"]=None
    g=cross.compare([a,b,c],210)["groups"][0]
    assert (g["attempts"],g["matched"],g["coinbase_only"],g["kraken_only"],g["neither"])==(3,0,1,1,1)
    assert g["mean_coinbase_minus_kraken_bps"] is None
    assert g["states"]["kraken"]["insufficient_depth"]==1
    assert g["states"]["kraken"]["capital_limit"]==1


def test_future_fee_book_and_balance_not_used():
    o=fixture()
    o["venues"]["coinbase"]["entry_fee"]["observed_at"]=111
    assert cross.evaluate(o,"coinbase",210,3600)["state"]=="missing_or_stale_fee"
    o=fixture()
    o["venues"]["coinbase"]["exit_book"]["observed_at"]=220
    assert cross.evaluate(o,"coinbase",210,3600)["state"]=="pending_book"
    o=fixture()
    o["venues"]["coinbase"]["balance"]["observed_at"]=101
    assert cross.evaluate(o,"coinbase",210,3600)["state"]=="balance_unavailable_at_decision"
    assert cross.compare([o],150)["groups"][0]["pending"]==1


def test_reject_mixed_fee_provenance_crossed_books_and_duplicates():
    o=fixture()
    o["venues"]["coinbase"]["exit_fee"]["provenance"]="account_reported"
    with pytest.raises(ValueError,match="mixed fee"):
        cross.compare([o],210)
    o=fixture()
    o["venues"]["coinbase"]["entry_book"]["bids"]=[[100,2]]
    with pytest.raises(ValueError,match="crossed"):
        cross.compare([o],210)
    o=fixture()
    with pytest.raises(ValueError,match="duplicate"):
        cross.compare([o,o],210)


def test_research_only_flags():
    r=cross.compare([fixture()],210)
    assert not r["actual_fills_verified"]
    assert not r["account_entitlement_verified"]
    assert not r["training_eligible"]
    assert not r["portfolio_pnl"]
