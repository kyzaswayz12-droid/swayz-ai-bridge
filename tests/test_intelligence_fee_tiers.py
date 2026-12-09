import pytest
from decimal import Decimal
from trading.scenarios import intelligence_fee_tiers as fees


def test_public_kraken_tiers_are_not_entitlements():
    low=fees.kraken_volume_case(0)
    assert low["taker_bps"]==80 and low["maker_bps"]==40
    assert not low["account_verified"]
    assert fees.kraken_volume_case("9999.99")["taker_bps"]==60
    assert fees.kraken_volume_case(10000)["taker_bps"]==38
    assert fees.kraken_volume_case(5000000)["taker_bps"]==12
    with pytest.raises(ValueError):
        fees.kraken_volume_case(-1)


def test_exact_asymmetric_break_even_and_rebate():
    for buy,sell in ((80,80),(40,80),(80,40),(40,40),(-2,10)):
        gross=fees.break_even_bps(buy,sell)
        assert abs(fees.net_bps(gross,buy,sell))<Decimal("1e-20")
        target=fees.break_even_bps(buy,sell,10)
        assert abs(fees.net_bps(target,buy,sell)-10)<Decimal("1e-20")
    assert fees.effective_fee(40,80,"0.25")==70
    with pytest.raises(ValueError):
        fees.effective_fee(40,80,1.1)


def test_account_metadata_rejects_future_stale_wrong_pair_and_public():
    snap=dict(venue="coinbase",pair="BTC-USD",observed_at=100,
              provenance="account_reported",evidence_ref="fixture",maker_bps=20,taker_bps=40)
    result=fees.account_rate(snap,"coinbase","BTC-USD",200)
    assert result["maker_bps"]=="20"
    assert not result["authenticity_verified"]
    assert fees.account_rate(snap,"coinbase","BTC-USD",99) is None
    assert fees.account_rate(snap,"coinbase","BTC-USD",3701) is None
    assert fees.account_rate(snap,"coinbase","ETH-USD",200) is None
    assert fees.account_rate(dict(snap,provenance="public_schedule"),"coinbase","BTC-USD",200) is None


def test_fee_savings_do_not_claim_maker_execution():
    study=fees.compare(50,50,50,20,40)
    assert Decimal(study["original_net_bps"])<0
    assert Decimal(study["cases"]["maker_maker"]["net_bps"])>0
    assert study["cases"]["maker_maker"]["maker_execution_assumed"]
    assert not study["executable_maker_fill_proven"]
    assert not study["training_eligible"]
