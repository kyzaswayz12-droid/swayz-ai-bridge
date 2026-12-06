import json
import sqlite3
import pytest
from trading.scenarios.economic_shadow import repriced_net, study, refresh_reporting
from ops.connector_health import economic_lines


def test_exact_fee_repricing():
    assert repriced_net(40, 50, 50) < 0
    assert repriced_net(40, 13, 13) > 0
    assert repriced_net(40, 0, 0) == pytest.approx(40)
    with pytest.raises(ValueError):
        repriced_net(40, -1, 10)


def test_read_only_sensitivity():
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE trials(seq, sid, venue, quantity, entry, due, fee);
      CREATE TABLE trade_lessons(seq, detail);
      INSERT INTO trials VALUES(1,59,'coinbase',0.01,60,120,50);
      INSERT INTO trials VALUES(2,59,'coinbase',0.01,60,120,50);
      INSERT INTO trials VALUES(3,59,'coinbase',0.01,120,240,50);
    """)
    net = repriced_net(40,50,50)
    detail = {"enter": {"evidence":{"entry":"filled","exit":"filled"},
                        "net_bps":net,"attribution_bps":{"midpoint_move":42,"fee_cost":40-net}},
              "delay":{"evidence":{"entry":"insufficient_depth","exit":"filled"}}}
    for seq in (1,2,3):
        db.execute("INSERT INTO trade_lessons VALUES(?,?)",
                   (seq,json.dumps(detail if seq != 2 else {"enter":{}})))
    before = list(db.iterdump())
    db.execute("PRAGMA query_only=ON")
    report = study(db)
    assert report["mode"] == "current_snapshot_descriptive_only"
    assert report["training_eligible"] is False
    groups = report["groups"]
    assert sum(g["settled"] for g in groups if g["action"]=="enter") == 3
    entry = next(g for g in groups if g["action"]=="enter" and g["registered_duration_seconds"]==60)
    assert entry["settled"] == 2
    assert entry["priced"] == entry["excluded"] == entry["cost_reversed"] == 1
    assert entry["cases"]["13"]["recovered_cost_reversed"] == 1
    assert entry["cases"]["50"]["recovered"] == 0
    assert list(db.iterdump()) == before


def test_hourly_reporting_is_read_only_and_failure_visible():
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE trials(seq, sid, venue, quantity, entry, due, fee);
      CREATE TABLE trade_lessons(seq, detail);
      INSERT INTO trials VALUES(1,56,'coinbase',0.001,60,660,50);
    """)
    net = repriced_net(40,50,50)
    lesson = {"evidence":{"entry":"filled","exit":"filled"}, "net_bps":net,
              "attribution_bps":{"midpoint_move":42,"fee_cost":40-net}}
    db.execute("INSERT INTO trade_lessons VALUES(?,?)",
               (1,json.dumps({"enter":lesson})))
    before = list(db.iterdump())
    db.execute("PRAGMA query_only=ON")
    report = refresh_reporting(db, None, 3600)
    assert report["state"] == "available"
    assert report["training_eligible"] is False
    assert report["priced"] == report["cost_reversed"] == 1
    assert report["cases"]["26"]["recovered"] == 1
    assert report["strongest"] is None
    assert refresh_reporting(db, report, 3610) is report
    assert refresh_reporting(db, report, 7200)["observed_at"] == 7200
    assert any("Hypothetical" in line for line in economic_lines(report))
    assert list(db.iterdump()) == before
    failed = refresh_reporting(sqlite3.connect(":memory:"), None, 3600)
    assert failed["state"] == "unavailable"
    assert refresh_reporting(db, failed, 3610)["state"] == "available"
    assert economic_lines(None) == ["Economics: awaiting first snapshot"]
