import csv
import gzip
import pytest
from trading.live_market_capture import BOOK_FIELDS, TRADE_FIELDS
from trading.scenarios import intelligence_coverage_manifest as manifest


def pair(tmp,start,seq):
    stem=f"coinbase-{start}-abcdef12-{seq}"
    for suffix,fields,rows in (
        ("book",BOOK_FIELDS,[("coinbase","BTC-USD",start,start,"true","bid",99,1),
                            ("coinbase","BTC-USD",start,start,"true","ask",101,1)]),
        ("trades",TRADE_FIELDS,[("coinbase","BTC-USD",start+1,start+1,seq,100,1,"sell")])):
        with gzip.open(tmp/f"{stem}.{suffix}.csv.gz","wt",newline="") as f:
            w=csv.writer(f)
            w.writerow(fields)
            w.writerows(rows)
    return stem+".trades.csv.gz"


def test_candidate_does_not_claim_complete_exchange_coverage(tmp_path):
    a,b=pair(tmp_path,100,1),pair(tmp_path,200,2)
    log=dict(venue="coinbase",session=a.removesuffix(".trades.csv.gz"),
        reason="rotation",book_rows=2,trade_rows=1)
    c=manifest.candidate(tmp_path,a,b,log,300)
    assert c["local_rotation_checks_passed"]
    assert c["start_us"]==100 and c["end_us"]==200
    assert c["side_convention"]=="aggressor"
    assert not c["complete"]
    assert not c["exchange_completeness_verified"]


def test_reject_count_mismatch_and_disconnection(tmp_path):
    a,b=pair(tmp_path,100,1),pair(tmp_path,200,2)
    log=dict(venue="coinbase",session=a.removesuffix(".trades.csv.gz"),
        reason="rotation",book_rows=2,trade_rows=2)
    with pytest.raises(ValueError,match="row count"):
        manifest.candidate(tmp_path,a,b,log,300)
    with pytest.raises(ValueError,match="rotation record"):
        manifest.candidate(tmp_path,a,b,dict(log,reason="TimeoutError"),300)
    with pytest.raises(ValueError,match="noncontiguous"):
        manifest.candidate(tmp_path,a,pair(tmp_path,300,3),log,400)
