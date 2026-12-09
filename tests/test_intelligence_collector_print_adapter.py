import gzip
import hashlib
from decimal import Decimal
import pytest
from trading.scenarios import intelligence_collector_print_adapter as adapter


def segment(tmp,start=100,end=200,seq=1,side="sell",convention="aggressor"):
    name=f"coinbase-{start}-abcdef12-{seq}.trades.csv.gz"
    raw=("exchange,symbol,local_timestamp,id,side,price,amount\n"
         f"coinbase,BTC-USD,{start+10},{seq},{side},100,2\n")
    blob=gzip.compress(raw.encode())
    (tmp/name).write_bytes(blob)
    return dict(filename=name,venue="coinbase",start_us=start,end_us=end,
        connection="abcdef12",sequence=seq,observed_us=end+1,
        sha256=hashlib.sha256(blob).hexdigest(),side_convention=convention,
        side_evidence_ref="fixture-convention",coverage_evidence_ref="fixture-coverage",
        complete=True)


def order():
    return dict(venue="coinbase",pair="BTC-USD",population="paper",side="buy",
        registered_us=90,arrival_us=105,deadline_us=190,quantity="1",
        limit_price="100",evidence_ref="fixture-order")


def test_adapter_end_to_end(tmp_path):
    m=segment(tmp_path)
    r=adapter.evaluate(tmp_path,order(),[m],220)
    assert Decimal(r["at_limit_opposing_volume"])==2
    assert r["zero_queue_at_limit_scenario"]=="1"
    assert r["simulated_fill_quantity"] is None
    assert not r["actual_fill_verified"]


def test_explicit_maker_side_inversion(tmp_path):
    m=segment(tmp_path,side="buy",convention="maker")
    assert adapter.load_segment(tmp_path,m,220)[0]["aggressor_side"]=="sell"
    with pytest.raises(ValueError,match="side convention"):
        adapter.load_segment(tmp_path,dict(m,side_convention="unknown"),220)


def test_hash_and_coverage_guards(tmp_path):
    m=segment(tmp_path)
    with pytest.raises(ValueError,match="digest"):
        adapter.load_segment(tmp_path,dict(m,sha256="bad"),220)
    with pytest.raises(ValueError,match="coverage"):
        adapter.load_segment(tmp_path,dict(m,complete=False),220)
    assert adapter.evaluate(tmp_path,order(),[m],200)["state"]=="pending"


def test_segments_must_be_contiguous(tmp_path):
    a=segment(tmp_path,100,150,1)
    b=segment(tmp_path,150,200,2)
    assert adapter.evaluate(tmp_path,order(),[a,b],220)["state"]=="descriptive_trade_print_sensitivity"
    assert adapter.evaluate(tmp_path,order(),[a,dict(b,sequence=3)],220)["state"]=="coverage_unknown"
    assert adapter.evaluate(tmp_path,order(),[a],220)["state"]=="coverage_unknown"


def test_path_and_row_bound(tmp_path,monkeypatch):
    m=segment(tmp_path)
    with pytest.raises(ValueError,match="finalized"):
        adapter.load_segment(tmp_path,dict(m,filename="../"+m["filename"]),220)
    monkeypatch.setattr(adapter,"MAX_BYTES",10)
    with pytest.raises(ValueError,match="too large"):
        adapter.load_segment(tmp_path,m,220)


def test_actual_collector_normalized_schema(tmp_path):
    from trading.live_market_capture import TRADE_FIELDS
    assert "trade_id" in TRADE_FIELDS and "aggressor_side" in TRADE_FIELDS
    m=segment(tmp_path)
    raw=",".join(TRADE_FIELDS)+"\ncoinbase,BTC-USD,109,110,123,100,2,sell\n"
    blob=gzip.compress(raw.encode())
    (tmp_path/m["filename"]).write_bytes(blob)
    m["sha256"]=hashlib.sha256(blob).hexdigest()
    assert adapter.load_segment(tmp_path,m,220)[0]["aggressor_side"]=="sell"
    with pytest.raises(ValueError,match="normalized collector"):
        adapter.load_segment(tmp_path,dict(m,side_convention="maker"),220)
    blob=gzip.compress(raw.replace(",sell\n",",\n").encode())
    (tmp_path/m["filename"]).write_bytes(blob)
    m["sha256"]=hashlib.sha256(blob).hexdigest()
    assert adapter.evaluate(tmp_path,order(),[m],220)["state"]=="coverage_unknown"
