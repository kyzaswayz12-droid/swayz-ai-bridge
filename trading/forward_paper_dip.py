"""Frozen read-only forward paper test for the BTC/USD seven-day dip rule."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import time
from urllib.error import URLError
from urllib.parse import urlencode

from .depth_replay import POLICY, VENUES, eligibility, sweep
from .execution_checks import SECOND_US
from .live_paper_score import market_inputs
from .market_sources import COINBASE_PRODUCTS, fetch_json

HOUR = 3600
START = 1796083200  # 2026-12-01 00:00 UTC
END = 1798761600  # 2027-01-01 00:00 UTC
HOLD = 72 * HOUR
LAG = HOUR
MINUTE = 60
SIGNAL_WINDOW = 10 * MINUTE
BOOK_DEADLINE = 20 * MINUTE
SUBMIT_OFFSET = 1 * SECOND_US
ARRIVAL_OFFSET = 2 * SECOND_US
SIZE = D("0.001")
LOOKBACK_HOURS = 168
FIRST_SIGNAL = START + (LOOKBACK_HOURS + 1) * HOUR
DEPTH = 10


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def manifest():
    return {
        "warmup_start_utc": iso(START), "first_signal_utc": iso(FIRST_SIGNAL),
        "entries_end_exclusive_utc": iso(END), "pair": "BTC/USD",
        "signal": "Coinbase BTC/USD 24h close change below zero and 7d close change above zero",
        "signal_source": "Coinbase Exchange public hourly candles", "signal_window_seconds": SIGNAL_WINDOW,
        "entry_lag_seconds": LAG, "hold_seconds_from_scheduled_entry": HOLD, "positions_per_venue": 1,
        "venues": list(VENUES), "size_btc": str(SIZE), "max_levels": DEPTH,
        "paper_fee_rate_per_side": str(POLICY.fee_rate),
        "quote_max_age_us": POLICY.max_quote_age_us, "max_spread_bps": str(POLICY.max_spread_bps),
        "max_venue_gap_bps": str(POLICY.max_venue_gap_bps),
        "book_submission_offset_us": SUBMIT_OFFSET, "book_arrival_offset_us": ARRIVAL_OFFSET,
        "archive_wait_seconds": BOOK_DEADLINE,
        "missing_entry": "cancel", "unfilled_exit": "retry at next hour and mark late",
        "fill_model": "captured limit book sweep with both venues fresh, full quantity required",
    }


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS trial (id INTEGER PRIMARY KEY CHECK (id = 1), rules TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS decisions (
            at INTEGER PRIMARY KEY, observed INTEGER NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS positions (
            venue TEXT NOT NULL, decision INTEGER NOT NULL, entry_at INTEGER NOT NULL,
            original_exit INTEGER NOT NULL, due INTEGER NOT NULL, state TEXT NOT NULL,
            buy_cost TEXT, pnl TEXT, PRIMARY KEY(venue, decision));
        CREATE UNIQUE INDEX IF NOT EXISTS position_per_venue ON positions(venue)
            WHERE state IN ('pending','open');
        CREATE TABLE IF NOT EXISTS attempts (
            venue TEXT NOT NULL, decision INTEGER NOT NULL, side TEXT NOT NULL,
            slot INTEGER NOT NULL, archived_at INTEGER NOT NULL, evidence TEXT NOT NULL,
            PRIMARY KEY(venue, decision, side, slot));
    """)
    with db:
        rules = canonical(manifest())
        db.execute("INSERT OR IGNORE INTO trial VALUES (1,?)", (rules,))
        if db.execute("SELECT rules FROM trial WHERE id=1").fetchone()[0] != rules:
            raise ValueError("Frozen rules differ from this trial's ledger")
    return db


def hourly_signal(at, fetch=fetch_json):
    last = at - HOUR
    left = last - LOOKBACK_HOURS * HOUR
    url = COINBASE_PRODUCTS + "BTC-USD/candles?" + urlencode(
        {"granularity": HOUR, "start": iso(left), "end": iso(at)},
    )
    candles = {}
    for row in fetch(url, expected_type=list, parse_float=D):
        hour = int(row[0])
        if left <= hour <= last:
            if hour in candles:
                raise ValueError("Duplicate Coinbase candle")
            close = D(row[4])
            if not close.is_finite() or close <= 0:
                raise ValueError("Invalid Coinbase close")
            candles[hour] = close
    if any(hour not in candles for hour in range(left, last + HOUR, HOUR)):
        raise ValueError("Incomplete Coinbase hourly lookback")
    yesterday = candles[last - 24 * HOUR]
    week_ago = candles[left]
    close = candles[last]
    payload = {"last_completed_bucket_utc": iso(last), "close": str(close), "prior_24h_close": str(yesterday),
               "prior_7d_close": str(week_ago), "source_sha256": sha256(canonical(
                   sorted((hour, str(price)) for hour, price in candles.items())
               ).encode()).hexdigest()}
    return close < yesterday and close > week_ago, payload


def encode_depth(book):
    if book is None:
        return None
    return {"received_at_us": book.received_us,
            "bids": [[str(price), str(size)] for price,size in book.bids],
            "asks": [[str(price), str(size)] for price,size in book.asks]}


def endpoint(books, venue, at, side):
    peer = "kraken" if venue == "coinbase" else "coinbase"
    submit = at * SECOND_US + SUBMIT_OFFSET
    arrive = at * SECOND_US + ARRIVAL_OFFSET
    snapshots = {label: {v: books.get(v, {}).get(mark) for v in VENUES}
                 for label, mark in (("submit", submit), ("arrival", arrive))}
    evidence = {label: {v: encode_depth(depth) for v, depth in available.items()}
                for label, available in snapshots.items()}
    for label, mark in (("submit", submit), ("arrival", arrive)):
        available = snapshots[label]
        error = eligibility(available[venue], available[peer], mark)
        if error:
            return {"state": error, "phase": label, "books": evidence}
    book = books[venue][arrive]
    quantity, notional, levels = sweep(book.asks if side == "buy" else book.bids, SIZE)
    detail = {"books": evidence, "quantity_btc": str(quantity), "levels_used": levels}
    if quantity != SIZE:
        return {"state": "insufficient_depth", **detail}
    return {"state": "filled", **detail, "notional_usd": str(notional),
            "fee_usd": str(notional * POLICY.fee_rate)}


def resolve(db, directory, now, sample=market_inputs):
    pending = db.execute("SELECT * FROM positions WHERE state IN ('pending','open') AND due <= ?",
                         (now - 2,)).fetchall()
    if not pending:
        return
    probes = {row["due"] * SECOND_US + offset for row in pending
              for offset in (SUBMIT_OFFSET, ARRIVAL_OFFSET)}
    books, _ = sample(directory, probes, set(), depth=DEPTH)
    for row in pending:
        venue, decision, at = (row[k] for k in ("venue", "decision", "due"))
        side = "buy" if row["state"] == "pending" else "sell"
        info = endpoint(books, venue, at, side)
        if info["state"] == "missing_book" and now - at < BOOK_DEADLINE:
            continue  # The segment containing the execution time may still be writing.
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?)",
                   (venue, decision, side, at, now, canonical(info)))
        if info["state"] == "filled":
            notional, fee = D(info["notional_usd"]), D(info["fee_usd"])
            if side == "buy":
                state, due, cost, pnl = "open", row["original_exit"], str(notional + fee), None
            else:
                state, due, cost, pnl = "closed", at, row["buy_cost"], str(notional - fee - D(row["buy_cost"]))
        elif side == "buy":
            state, due, cost, pnl = "cancelled", at, None, None
        else:
            current_hour = now // HOUR * HOUR
            retry = current_hour if now - current_hour < BOOK_DEADLINE else current_hour + HOUR
            state, due, cost, pnl = "open", max(at + HOUR, retry), row["buy_cost"], None
        db.execute("UPDATE positions SET state=?,due=?,buy_cost=?,pnl=? WHERE venue=? AND decision=?",
                   (state, due, cost, pnl, venue, decision))


def tick(db, directory, now=None, signal=hourly_signal, sample=market_inputs):
    run_at = int(time()) if now is None else now
    hour = run_at // HOUR * HOUR
    with db:
        db.execute("BEGIN IMMEDIATE")
        resolve(db, directory, run_at, sample)
        last_decision = db.execute("SELECT MAX(at) FROM decisions").fetchone()[0]
        first_missing = FIRST_SIGNAL if last_decision is None else last_decision + HOUR
        for missing in range(first_missing, min(hour, END), HOUR):
            db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (missing, run_at, "missed_observation", "{}"))
        if START <= hour < END and hour >= first_missing:
            if hour + LAG >= END or run_at - hour > SIGNAL_WINDOW:
                state, detail = "entries_closed" if hour + LAG >= END else "missed_observation", {}
            else:
                try:
                    qualifies, detail = signal(hour)
                except (OSError, URLError) as error:
                    return {"state": "awaiting_valid_hourly_candles", "reason": type(error).__name__}
                except ValueError:
                    state, detail = "data_gap", {"reason": "invalid_or_incomplete_closed_candles"}
                else:
                    observed_at = int(time()) if now is None else run_at
                    if observed_at > hour + SIGNAL_WINDOW:
                        state = "missed_observation"
                    else:
                        state = "signal" if qualifies else "sit_out"
                    run_at = observed_at
                if state == "signal":
                    detail["venues"] = {}
                    for venue in VENUES:
                        busy = db.execute(
                            "SELECT 1 FROM positions WHERE venue=? AND state IN ('pending','open')",
                            (venue,),
                        ).fetchone()
                        # A fill after this hour's decision timestamp cannot free that decision.
                        busy = busy or db.execute(
                            "SELECT 1 FROM positions WHERE venue=? AND state='closed' AND due>=? AND entry_at<=?",
                            (venue, hour, hour),
                        ).fetchone()
                        detail["venues"][venue] = "occupied" if busy else "scheduled"
                        if not busy:
                            entry = hour + LAG
                            db.execute("INSERT INTO positions VALUES (?,?,?,?,?,'pending',NULL,NULL)",
                                       (venue, hour, entry, entry + HOLD, entry))
            db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (hour, run_at, state, canonical(detail)))
    return report(db, run_at)


def report(db, now):
    positions = [dict(row) for row in db.execute("SELECT * FROM positions ORDER BY decision,venue")]
    closed = [row for row in positions if row["state"] == "closed"]
    return {
        "state": "armed" if now < START else "warming_up" if now < FIRST_SIGNAL else "collecting" if now < END else
                 "settling" if any(row["state"] in ("open","pending") for row in positions) else "complete",
        "trial_sha256": sha256(canonical(manifest()).encode()).hexdigest(),
        "decisions": dict(db.execute("SELECT state,COUNT(*) FROM decisions GROUP BY state").fetchall()),
        "positions": dict(Counter(row["state"] for row in positions)),
        "venue_net_usd": {venue: str(sum((D(row["pnl"]) for row in closed if row["venue"] == venue), D(0)))
                          for venue in VENUES},
        "completed_round_trips": len(closed),
        "late_exits": sum(row["due"] > row["original_exit"] for row in closed),
        "cash_net_usd": "0",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("manifest","tick","status"))
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--database", type=Path)
    args = parser.parse_args()
    if args.command == "manifest":
        value = manifest()
    else:
        if not args.database or (args.command == "tick" and not args.captures):
            parser.error("Database required, with captures for tick")
        with connect(args.database) as db:
            value = tick(db, args.captures) if args.command == "tick" else report(db, int(time()))
    print(canonical(value))


if __name__ == "__main__":
    main()
