"""Scheduled read-only BTC and connected scenario paper learning."""

import argparse
import json
import time
from contextlib import closing
from pathlib import Path

from . import forward_btc as btc
from .forward_feeds import ingest, requirements, setup
from .forward_hourly import candle, hourly_decisions
from .forward_ledger import database, number, resolve, start, train

ROOT = Path("/var/lib/swayz-continuous-learning")
CAPTURES = Path("/var/lib/swayz-market-capture")
INBOX = Path("/var/lib/swayz-scenario-inbox")


def status(db, now, detail=False):
    def counts(table, field):
        return dict(
            db.execute(f"SELECT {field},count(*) FROM {table} GROUP BY {field}")
        )

    answer = {
        "armed_at": db.execute(
            "SELECT value FROM settings WHERE key='armed'"
        ).fetchone()[0],
        "newest_book": dict(
            db.execute("SELECT venue,max(at) FROM marks GROUP BY venue")
        ),
        "decisions": db.execute("SELECT count(*) FROM decisions").fetchone()[0],
        "outcomes": counts("outcomes", "status"),
        "models": counts("models", "status"),
        "connector_messages": counts("messages", "status"),
        "enrollments": counts("admissions", "state"),
    }
    answer["pending"] = answer["decisions"] - sum(answer["outcomes"].values())
    if detail:
        topics = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT topic FROM frames WHERE known<=? AND expires>?",
                (now, now),
            )
        }
        topics.update(
            r[0]
            for r in db.execute(
                "SELECT DISTINCT topic FROM bars WHERE at BETWEEN ? AND ?",
                (now - 900, now),
            )
        )
        answer["unavailable_minutes_by_reason"] = counts("unavailable", "reason")
        fresh = (
            len(answer["newest_book"]) == 2
            and min(answer["newest_book"].values()) >= now - 600
        )
        if fresh:
            topics.update(("coinbase.depth", "kraken.depth"))
            # For #51/#59 the native paper adapter schedules and prices a future arrival.
            topics.add("paper.arrival")
        by_id = dict(db.execute("SELECT sid,count(*) FROM decisions GROUP BY sid"))
        answer["scenarios"] = {
            sid: {
                "missing_inputs": sorted(set(req) - topics),
                "decisions": by_id.get(sid, 0),
            }
            for sid, req in requirements().items()
        }
        answer["recent_skips"] = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM admissions WHERE state='skipped' ORDER BY rowid DESC LIMIT 10"
            )
        ]
        answer["recent_connector_errors"] = [
            dict(r)
            for r in db.execute(
                "SELECT name,reason FROM messages WHERE status='rejected' ORDER BY rowid DESC LIMIT 10"
            )
        ]
        answer["latest_lessons"] = [
            dict(r)
            for r in db.execute("""SELECT sid,event,policy,control,
            json_extract(detail,'$.better_choice') AS better_choice,json_extract(detail,'$.regret_bps') AS regret_bps
            FROM outcomes JOIN decisions USING(seq) WHERE status='complete' ORDER BY learned_at DESC LIMIT 5""")
        ]
    return answer


def run(db, command, captures, inbox, sizes, fees, clock=time.time, detail=False):
    if (
        not sizes
        or len(sizes) != len(set(sizes))
        or not all(number(q) and q > 0 for q in sizes)
    ):
        raise ValueError("Use distinct, positive BTC paper sizes")
    if set(fees) != set(btc.VENUES) or not all(
        number(f) and 0 <= f < 10000 for f in fees.values()
    ):
        raise ValueError("Specify valid per-side fee assumptions on both venues")
    setup(db)
    # Serialize timer, manual and catch-up invocations. SQLite rolls back interrupted steps.
    db.execute("BEGIN IMMEDIATE")
    try:
        now = int(clock())
        boundary = start(db, now)
        if command == "tick" and now > boundary:
            if not captures.is_dir() or not inbox.is_dir():
                raise FileNotFoundError(
                    "Capture directory or connector inbox unavailable"
                )
            before = db.execute(
                "SELECT coalesce(max(seq),0) FROM decisions"
            ).fetchone()[0]
            btc.collect_marks(db, captures, now, boundary)
            candle(db, captures, now, boundary)
            now = int(clock())
            ingest(db, inbox, now, boundary)
            now = int(clock())
            state = btc.observations(db, now, sizes, fees)
            if state == "BTC_observed":
                hourly_decisions(db, now, sizes, fees)
            btc.settle(db, now)
            for r in db.execute(
                """SELECT d.* FROM decisions d LEFT JOIN outcomes o USING(seq)
                   WHERE o.seq IS NULL AND json_extract(plan,'$.source')='connector' AND due<=?""",
                (now - 86400,),
            ).fetchall():
                resolve(
                    db,
                    r,
                    now,
                    "incomplete",
                    {"reason": "connector_outcome_overdue_24h"},
                )
            db.execute("DELETE FROM marks WHERE at<?", (now - 2 * 86400,))
            db.execute("DELETE FROM unavailable WHERE at<?", (now - 2 * 86400,))
            db.execute("DELETE FROM bars WHERE at<?", (now - 91 * 86400,))
            db.execute(
                "DELETE FROM frames WHERE expires<? AND event NOT IN (SELECT event FROM windows)",
                (now - 2 * 86400,),
            )
        elif command == "train" and now > boundary:
            state = train(db, now)
        else:
            state = (
                "armed_waiting_for_prospective_data" if now <= boundary else "status"
            )
        result = dict(state=state, eligible_from=boundary, **status(db, now, detail))
        if (
            command == "tick"
            and now > boundary
            and db.execute(
                "SELECT 1 FROM decisions WHERE seq>? AND entry<=? LIMIT 1",
                (before, int(clock())),
            ).fetchone()
        ):
            raise RuntimeError(
                "Missed prospective entry while processing. Retry on the next tick."
            )
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("tick", "train", "status"))
    parser.add_argument("--database", type=Path, default=ROOT / "paper.sqlite3")
    parser.add_argument("--captures", type=Path, default=CAPTURES)
    parser.add_argument("--inbox", type=Path, default=INBOX)
    parser.add_argument("--sizes", type=float, nargs="+", default=[0.001, 0.01, 0.1])
    parser.add_argument(
        "--coinbase-fee-bps", type=float, default=btc.DEFAULT_FEES["coinbase"]
    )
    parser.add_argument(
        "--kraken-fee-bps", type=float, default=btc.DEFAULT_FEES["kraken"]
    )
    parser.add_argument("--detail", action="store_true")
    args = parser.parse_args()
    with closing(database(args.database)) as db:
        result = run(
            db,
            args.command,
            args.captures,
            args.inbox,
            args.sizes,
            {"coinbase": args.coinbase_fee_bps, "kraken": args.kraken_fee_bps},
            detail=args.detail,
        )
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
