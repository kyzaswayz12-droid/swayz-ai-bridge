from datetime import date, datetime, timezone
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from trading.live_market_capture import Feed
from trading.scenarios import adoption, forward_ledger as ledger, monthly_screen as ms
from trading.scenarios import forward_stage as stage, learner_watchdog as watch
from trading.scenarios.continuous import run
from trading.scenarios.forward_btc import DEFAULT_FEES
from trading.scenarios.session_calendar import session


def stamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def test_preregistered_numbers_and_calendar():
    assert adoption.sample_target(150) == 208
    assert adoption.sample_target(300) == 830
    assert adoption.sample_target(0) == 200
    assert adoption.bh({"a": 0.01, "b": 0.04, "c": 1}) == {"c": 1, "b": 0.06, "a": 0.03}
    assert session(date(2026, 12, 25)) is None
    assert session(date(2026, 12, 24))[2] - session(date(2026, 12, 24))[1] == 3.5 * 3600
    assert session(date(2027, 3, 19))[1] != session(date(2027, 3, 19))[3]
    assert session(date(2027, 4, 1))[1] == session(date(2027, 4, 1))[3]
    assert session(date(2029, 1, 2)) is None


def test_capture_normalizes_and_preserves_unknown_side():
    base = {"price": "100", "size": "1", "trade_id": "001"}
    assert Feed("coinbase").trade(dict(base, side="sell"), 1, 2, "size")[-1] == "buy"
    assert Feed("kraken").trade(dict(base, side="sell"), 1, 2, "size")[-1] == "sell"
    assert Feed("kraken").trade(base, 1, 2, "size")[-1] == ""
    with pytest.raises(ValueError):
        Feed("coinbase").trade(dict(base, side="invalid"), 1, 2, "size")


def write_sample(db, scope, now, event, signal=True):
    plan = {
        "arm": "signal" if signal else "control",
        "match_regime": [1, 0],
        "source": "example",
    }
    ledger.decide(
        db,
        sid=1,
        scope=[scope],
        event=event,
        now=now,
        entry=now + 1,
        due=now + 120,
        features={"price": 1},
        plan=plan,
    )
    row = db.execute(
        "SELECT * FROM decisions WHERE event=? AND issued=?", (event, now)
    ).fetchone()
    net = 50.0 if signal else 15.0
    return row, net


def test_run_heartbeat_readonly_watchdog_and_retry(tmp_path):
    path = tmp_path / "paper.sqlite3"
    db = ledger.database(path)
    t = stamp("2026-11-29")
    run(db, "tick", tmp_path, tmp_path, [0.01], DEFAULT_FEES, clock=lambda: t)
    assert watch.inspect(path, t)["last_tick"] == t
    with patch.object(watch, "send", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            watch.watch(path, tmp_path, tmp_path / "hook", t + 1201)
    with patch.object(watch, "send") as send:
        watch.watch(path, tmp_path, tmp_path / "hook", t + 1202)
        watch.watch(path, tmp_path, tmp_path / "hook", t + 1203)
        assert send.call_count == 1
        watch.watch(path, tmp_path, tmp_path / "hook", t)
        assert not (tmp_path / "incident.json").exists()
    with patch.object(watch, "CAP", 1000), patch.object(watch, "send") as send:
        issues = watch.watch(path, tmp_path, tmp_path / "hook", t)["issues"]
        assert any("95%" in msg for msg in issues)
        assert send.call_count == 1
    with pytest.raises(ValueError):
        ledger.decide(
            db,
            sid=1,
            scope=["f"],
            event="e",
            now=t,
            entry=t + 2,
            due=t + 5,
            features={"n": 1},
            plan={"known_at": t + 1},
        )
    db.close()


def test_training_floor_and_hash(tmp_path):
    db = ledger.database(tmp_path / "d")
    base = stamp("2026-12-01")

    for i in range(120):
        # 120 windows over fewer than 28 dates.
        row, net = write_sample(db, "floor", base + i * 3600, str(i))
        ledger.resolve(db, row, row["due"], "complete", {}, net, 0.0)
    scope = db.execute("SELECT scope FROM decisions LIMIT 1").fetchone()[0]
    assert not ledger.train(db, base + 32 * 86400, eligible={scope})
    for i in range(5, 29):
        row, net = write_sample(db, "floor", base + i * 86400, "add" + str(i))
        ledger.resolve(db, row, row["due"], "complete", {}, net, 0.0)
    result = ledger.train(db, base + 32 * 86400, eligible={scope})
    assert len(result) == 1
    model = json.loads(db.execute("SELECT artifact FROM models").fetchone()[0])
    assert model["preregistration"]["review_n"] == 200
    assert model["preregistration"]["policy_hash"] == ms.POLICY_HASH
    db.close()


def test_monthly_family_burn_quarter_and_cost_boundary(tmp_path):
    db = ledger.database(tmp_path / "d")
    base = stamp("2027-01-01")
    # Populate 241 per-spec decisions over ten fresh weeks. Include late enrollees.
    plan = {"review_n": 200, "pilot_sd_bps": 1, "policy_hash": ms.POLICY_HASH}
    scope = None
    for i in range(280):
        at = base + i * 21600 + 60
        row, net = write_sample(db, "alpha", at, str(i), i % 2 == 0)
        scope = row["scope"]
        pred = {
            "incumbent": [0.0, 10.0],
            "constant": [0.0, 10.0],
            "candidate": [net, 0.0],
            "choice": "comparator",
        }
        db.execute(
            "UPDATE decisions SET candidate='M',prediction=? WHERE seq=?",
            (ledger.encode(pred), row["seq"]),
        )
        ledger.resolve(
            db,
            row,
            row["due"],
            "complete",
            {"gross_policy": net + 5, "gross_control": 0},
            net,
            0.0,
        )
    db.execute(
        "INSERT INTO models VALUES ('M',?,?,0,'candidate',?,NULL)",
        (scope, base - 1, ledger.encode({"preregistration": plan})),
    )
    cutoff = stamp("2027-04-01")
    write_sample(db, "late", cutoff - 600, "late")
    earlier = adoption.evaluate(db, scope, stamp("2027-02-01"), "2027-Q1")
    assert earlier["state"] == "collecting"
    results = adoption.close_month(db, cutoff, cutoff + 3600)
    assert results == [{"model": "M", "adopted": True}]
    reports = [
        json.loads(r[0]) for r in db.execute("SELECT report FROM adoption_family")
    ]
    assert len(reports) == 2 and all(r["family_count"] == 2 for r in reports)
    assert db.execute("SELECT count(*) FROM burned_windows").fetchone()[0] == 280
    assert not adoption.close_month(db, cutoff, cutoff + 7200)
    db.execute(
        "INSERT INTO models VALUES ('M2',?,?,0,'candidate',?,NULL)",
        (scope, base - 1, ledger.encode({"preregistration": plan})),
    )
    assert (
        adoption.evaluate(db, scope, cutoff, "2027-Q1")["state"]
        == "quarter_already_reviewed"
    )
    assert adoption.evaluate(db, scope, cutoff, "2027-Q2")["resolved"] == 0
    db.close()


def test_sparse_missing_and_activity(tmp_path):
    db = ledger.database(tmp_path / "x")
    now = stamp("2026-12-08")
    fees = DEFAULT_FEES
    book = ledger.encode({"asks": [["101", "2"]], "bids": [["99", "2"]]})
    for t in range(now - 20 * 60, now + 1, 60):
        for v in fees:
            db.execute("INSERT INTO marks VALUES (?,?,?,?)", (t, v, book, 1.0))
    stage.observe(db, now, [0.01], fees)
    ids = {r[0] for r in db.execute("SELECT sid FROM decisions")}
    assert 60 in ids and not {41, 43, 54, 56} & ids
    rows = db.execute("SELECT * FROM decisions WHERE sid=60").fetchall()
    for t in (rows[0]["entry"], rows[0]["due"]):
        for v in fees:
            db.execute("INSERT INTO marks VALUES (?,?,?,?)", (t, v, book, 1.0))
    stage.settle(db, rows[0]["due"])
    outcome = db.execute(
        "SELECT * FROM outcomes WHERE seq=?", (rows[0]["seq"],)
    ).fetchone()
    assert outcome["status"] == "complete"
    assert outcome["policy"] < outcome["control"]
    assert (
        json.loads(outcome["detail"])["gross_policy"]
        == json.loads(outcome["detail"])["gross_control"]
    )
    db.close()


def test_negative_review_burns_windows(tmp_path):
    db = ledger.database(tmp_path / "negative")
    base = stamp("2027-01-01")
    target = {"review_n": 200, "policy_hash": ms.POLICY_HASH}
    for i in range(280):
        row, net = write_sample(db, "loss", base + i * 21600 + 61, str(i), i % 2 == 0)
        scope = row["scope"]
        pred = {
            "incumbent": [0.0, 0.0],
            "constant": [0.0, 0.0],
            "candidate": [50.0, 0.0],
            "choice": "comparator",
        }
        db.execute(
            "UPDATE decisions SET candidate='M',prediction=? WHERE seq=?",
            (ledger.encode(pred), row["seq"]),
        )
        ledger.resolve(
            db,
            row,
            row["due"],
            "complete",
            {"gross_policy": net, "gross_control": 0},
            -10.0,
            0.0,
        )
    db.execute(
        "INSERT INTO models VALUES ('M',?,?,0,'candidate',?,NULL)",
        (scope, base - 1, ledger.encode({"preregistration": target})),
    )
    cutoff = stamp("2027-04-01")
    assert adoption.close_month(db, cutoff, cutoff + 5) == [
        {"model": "M", "adopted": False}
    ]
    assert db.execute("SELECT count(*) FROM burned_windows").fetchone()[0] == 280
    db.close()


def test_premium_settlement_preserves_missing_and_thin_legs(tmp_path):
    db = ledger.database(tmp_path / "paper.sqlite3")
    now = stamp("2026-12-01")
    for size in (0.01, 0.1):
        stage.record(db, 55, "kraken", now, now, size, DEFAULT_FEES, True, {"premium_bps": 2.0})
    entry, due = db.execute("SELECT entry,due FROM decisions LIMIT 1").fetchone()
    deep = {"asks": [["101", "1"]], "bids": [["100", "1"]]}
    # Keep five small levels and an additional visible level. Pricing uses all six.
    thin = {**deep, "bids": [["100", "0.001"]] * 5 + [["99", "0.015"]]}
    for venue, at, book in (("coinbase", entry, deep), ("coinbase", due, thin), ("kraken", due, deep)):
        db.execute("INSERT INTO marks VALUES (?,?,?,?)", (at, venue, json.dumps(book), 1))
    db.execute("INSERT INTO unavailable VALUES (?,?,?)", (entry, "kraken", "missing_trade_coverage"))

    def outcomes():
        return db.execute("SELECT status,detail,policy,control FROM outcomes ORDER BY seq").fetchall()

    stage.settle(db, due + 7199)
    assert not outcomes()
    stage.settle(db, due + 7200)
    rows = outcomes()
    assert len(rows) == 2 and all((r["status"], r["policy"], r["control"]) == ("incomplete", None, None) for r in rows)
    small, large = (json.loads(r["detail"]) for r in rows)
    missing = {"venue": "kraken", "phase": "entry", "at": entry, "side": "asks",
               "reason": "missing_mark", "capture_reason": "missing_trade_coverage"}
    shallow = {"venue": "coinbase", "phase": "exit", "at": due, "side": "bids",
               "reason": "insufficient_visible_depth", "visible_btc": "0.020"}
    assert small["unpriced_legs"] == [missing] and small["requested_btc"] == 0.01
    assert large["unpriced_legs"] == [shallow, missing] and large["requested_btc"] == 0.1
    assert small["reason"] == large["reason"] == "missing_covered_books_signed_flow_or_depth"
    db.execute("INSERT INTO marks VALUES (?,?,?,?)", (entry, "kraken", json.dumps(deep), 1))
    stage.settle(db, due + 7300)
    assert outcomes() == rows
    db.close()


def test_premium_late_book_before_deadline_can_still_settle(tmp_path):
    db = ledger.database(tmp_path / "paper.sqlite3")
    now = stamp("2026-12-01")
    stage.record(db, 55, "coinbase", now, now, 0.1, DEFAULT_FEES, True, {"premium_bps": 2.0})
    entry, due = db.execute("SELECT entry,due FROM decisions").fetchone()
    book = json.dumps({"asks": [["101", "0.10"]], "bids": [["100", "0.1"]]})
    for venue in stage.VENUES:
        db.execute("INSERT INTO marks VALUES (?,?,?,?)", (entry, venue, book, 1))
    stage.settle(db, due + 60)
    assert db.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 0
    for venue in stage.VENUES:
        db.execute("INSERT INTO marks VALUES (?,?,?,?)", (due, venue, book, 1))
    stage.settle(db, due + 120)
    row = db.execute("SELECT status,detail,policy,control FROM outcomes").fetchone()
    assert row["status"] == "complete" and "unpriced_legs" not in json.loads(row["detail"])
    assert row["policy"] != row["control"]
    db.close()
