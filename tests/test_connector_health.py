import json
import sqlite3

from ops.connector_health import connector_lines, SYMBOLS
from trading.scenarios.forward_rotation import EXPANDED_FEES


def test_persisted_connector_rows_and_missing_source(tmp_path):
    assert set(SYMBOLS) == set(EXPANDED_FEES)
    for file, statements in (
        ("swayz-continuous-learning/paper.sqlite3", [
            ("CREATE TABLE bars(topic,at,received)", ()),
            ("INSERT INTO bars VALUES(?,?,?)", ("ETH-USD.hourly", 3600, 3660))]),
        ("swayz-expanded-paper/rotation.sqlite", [
            ("CREATE TABLE rotation(slot,report)", ()),
            ("INSERT INTO rotation VALUES(?,?)", (1, json.dumps(dict(observed_at=3660, books={"ETH": []}))))]),
        ("swayz-yields/observations.sqlite", [
            ("CREATE TABLE yields(series,day,rate,received)", ()),
            ("INSERT INTO yields VALUES(?,?,?,?)", ("DGS2", "2026-12-01", 4.8, 3660))]),
    ):
        path = tmp_path / file
        path.parent.mkdir()
        with sqlite3.connect(path) as db:
            for statement, args in statements:
                db.execute(statement, args)
    accepted, portfolio, treasury = connector_lines(tmp_path)
    assert "ETH-USD closed 01 Jan 01:00 UTC, received 01 Jan 01:01 UTC" in accepted
    assert "QQQ awaiting first bar" in accepted
    assert "quotes 1/19: ETH" in portfolio
    assert "2Y 4.8% for 2026-12-01" in treasury and "10Y awaiting" in treasury
    path.unlink()
    assert connector_lines(tmp_path) == [accepted, portfolio, "Treasury yields: data unavailable"]
    assert not path.exists()
