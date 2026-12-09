from trading.scenarios import intelligence_benchmark as benchmark


def test_end_to_end_synthetic_workload():
    result=benchmark.run(scopes=1,rows_per_day=5)
    assert result["mode"]=="synthetic_only"
    assert result["rows"]==145
    assert result["status"]["captured"]==145
    assert result["status"]["settled"]==145
    assert result["status"]["pending"]==0
    assert result["status"]["published_models"]==1
    assert result["model_receipts"]==5
    assert result["evaluated_models"]==1
    assert result["database_bytes"]>0
    assert result["process_peak_rss_bytes"]>0
    assert result["capture_rows_per_second"]>0
    assert not result["promotion_eligible"]
