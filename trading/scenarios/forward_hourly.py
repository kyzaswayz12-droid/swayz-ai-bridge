"""Closed BTC candles from continuous print coverage, using the registered hourly screens."""

import csv
import gzip
import json
import math
from decimal import Decimal

import pandas as pd

from trading.live_paper_score import _ARCHIVE, trade_path

from .forward_ledger import decide, encode
from .hourly import signals

HOUR = 3600


def candle(db, captures, now, boundary, *, closed=None):
    if closed is None:
        closed = now // HOUR * HOUR
    opened = closed - HOUR
    if (
        opened < boundary
        or db.execute(
            "SELECT 1 FROM bars WHERE topic='btc.hourly' AND at=?", (closed,)
        ).fetchone()
    ):
        return
    coverage = db.execute(
        "SELECT count(*),sum(volume) FROM marks WHERE venue='coinbase' AND at>? AND at<=?",
        (opened, closed),
    ).fetchone()
    if coverage[0] != 60 or not coverage[1]:
        return
    files = []
    for p in captures.glob("coinbase-*.book.csv.gz"):
        m = _ARCHIVE.fullmatch(p.name)
        if m and (opened - 3601) * 1000000 <= int(m[2]) < closed * 1000000:
            files.append((int(m[2]), trade_path(p)))
    closes = []
    amount = Decimal(0)
    seen = set()
    for _, path in sorted(files):
        try:
            with gzip.open(path, "rt", newline="") as stream:
                for r in csv.DictReader(stream):
                    stamp = int(r["local_timestamp"])
                    if not opened * 1000000 <= stamp < closed * 1000000:
                        continue
                    if (
                        r["trade_id"] in seen
                        or r["exchange"] != "coinbase"
                        or r["symbol"] != "BTC-USD"
                    ):
                        return
                    p, q = Decimal(r["price"]), Decimal(r["amount"])
                    if not p.is_finite() or not q.is_finite() or min(p, q) <= 0:
                        return
                    seen.add(r["trade_id"])
                    amount += q
                    closes.append((stamp, float(p)))
        except FileNotFoundError:
            return
    if not closes or not math.isclose(float(amount), coverage[1], rel_tol=1e-10):
        return
    closes.sort(key=lambda x: x[0])
    prices = [p for _, p in closes]
    bar = {
        "open": prices[0],
        "high": max(prices),
        "low": min(prices),
        "close": prices[-1],
        "volume": float(amount),
    }
    db.execute(
        "INSERT INTO bars VALUES ('btc.hourly',?,?,?)", (closed, now, encode(bar))
    )


def hourly_decisions(db, now, sizes, fees):
    closed = now // HOUR * HOUR
    if now - closed > 900:
        return
    rows = db.execute(
        "SELECT at,data FROM bars WHERE topic='btc.hourly' AND at BETWEEN ? AND ? ORDER BY at",
        (closed - 90 * 86400, closed),
    ).fetchall()
    if len(rows) < 25 or rows[-1]["at"] != closed:
        return
    # Never bridge missing bars. Older discontinuous bits cannot masquerade as a full lookback.
    first = len(rows) - 1
    while first and rows[first]["at"] - rows[first - 1]["at"] == HOUR:
        first -= 1
    rows = rows[first:]
    if len(rows) < 25:
        return
    frame = pd.DataFrame(
        [json.loads(r["data"]) for r in rows],
        index=pd.to_datetime([r["at"] - HOUR for r in rows], unit="s", utc=True),
    )
    masks, features, cutoff = signals(frame, prospective=True)
    t = frame.index[-1]
    local = t.tz_convert("Europe/London")
    day = local.date().isoformat()
    last = features.iloc[-1]
    for sid, (signal, control) in masks.items():
        if sid in (1, 4, 8, 10, 31, 32) and len(rows) < {4: 73, 8: 337, 10: 217}.get(
            sid, 49
        ):
            continue
        if sid == 39 and len(rows) < 24 * 60 + 2:
            continue
        if sid in (11, 12, 14, 16, 19) and not math.isfinite(last.relvol):
            continue
        if sid == 11 and not math.isfinite(cutoff.iloc[-1]):
            continue
        if sid == 28 and len(rows) < 73:
            continue
        # #39's comparator is cash on the same extreme event.
        arm = (
            "signal"
            if signal.iloc[-1]
            else "control" if control.iloc[-1] and sid != 39 else None
        )
        if arm is None:
            continue
        entry = closed + HOUR
        due = closed + 3 * HOUR
        if sid in (2, 11, 21):
            end_hour = 12 if sid == 21 else 16
            due = int(
                (local.tz_localize(None).normalize() + pd.Timedelta(hours=end_hour))
                .tz_localize("Europe/London")
                .timestamp()
            )
        if (
            entry >= due
            or pd.Timestamp(due, unit="s", tz="UTC").tz_convert("Europe/London").date()
            != local.date()
        ):
            continue
        attrs = {
            k: float(v) for k, v in last.items() if k != "relvol" and math.isfinite(v)
        }
        if "move24" not in attrs or "vol24" not in attrs:
            continue
        if sid in (11, 12, 14, 16, 19):
            attrs["relvol"] = float(last.relvol)
        attrs["registered_signal"] = float(arm == "signal")
        # Ordinary exit variants compare liquidating an existing long now with later liquidation.
        exiting = sid in (32, 34)
        for size in sizes:
            plan = {
                "source": "capture",
                "known_at": closed,
                "quantity": size,
                "fees": fees,
                "arm": arm,
                "position_at_decision": "long" if exiting else "cash",
                "policy": "cash" if exiting else "coinbase",
                "comparator": "coinbase" if exiting else "cash",
                "actions": (
                    {"policy": "exit", "comparator": "hold"}
                    if exiting
                    else {"policy": "enter", "comparator": "sit_out"}
                ),
            }
            decide(
                db,
                sid=sid,
                scope=[
                    "hourly-BTC/USD",
                    "coinbase",
                    "BTC",
                    "USD",
                    size,
                    fees["coinbase"],
                    "hourly-forward-v1",
                ],
                event=day + "/" + arm,
                now=now,
                entry=entry,
                due=due,
                features=attrs,
                plan=plan,
            )
