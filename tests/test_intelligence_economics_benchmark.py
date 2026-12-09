import pytest
from trading.scenarios.intelligence_economics_benchmark import run


def test_economics_benchmark_smoke():
    r=run(days=2,slots=3,sizes=2,prints_per_segment=10)
    assert r["registrations"]==r["matched"]==12
    assert r["marks"]==24 and r["archive_tick_count"]==12
    assert r["raw_prints_processed"]==20
    assert r["archive_allocated_bytes"]>0
    assert r["peak_process_rss_bytes"]>0
    assert r["wall_seconds"]>0 and r["cpu_seconds"]>0
    assert len(r["archive_daily_allocated_bytes"])==2
    assert [d["registrations_total"] for d in r["daily_performance"]]==[6,12]
    assert all(d["archive_tick_count"]==6 for d in r["daily_performance"])
    assert sum(d["archive_tick_count"] for d in r["daily_performance"])==r["archive_tick_count"]
    assert r["last_day_to_first_day_p95_ratio"]>0
    assert not r["host_capacity_verified"]
    assert not r["raw_retention_projection_included"]
    assert not r["promotion_eligible"]


def test_workload_bounds():
    with pytest.raises(ValueError,match="bounds"):
        run(days=30,slots=1440,sizes=10)
