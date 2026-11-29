"""Scheduled read-only BTC and connected scenario paper learning."""

import argparse
import json
import time
from contextlib import closing
from pathlib import Path

from . import forward_btc as btc
from . import forward_stage, monthly_screen, adoption
from .forward_feeds import ingest, requirements, setup
from .forward_hourly import candle, hourly_decisions
from .forward_ledger import database, number, resolve, start, train
from .forward_prints import collect_prints, observe_prints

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
        answer["captures_checkpointed"] = db.execute(
            "SELECT count(*) FROM capture_progress"
        ).fetchone()[0]
        fresh = (
            len(answer["newest_book"]) == 2
            and min(answer["newest_book"].values()) >= now - 600
        )
        if fresh:
            topics.update(("coinbase.depth", "kraken.depth"))
            # For #51/#59 the native paper adapter schedules and prices a future arrival.
            topics.add("paper.arrival")
        for (venue,) in db.execute(
            "SELECT DISTINCT venue FROM print_minutes WHERE at BETWEEN ? AND ?",
            (now - 600, now),
        ):
            topics.update((venue + ".trades", "btc.trades", "btc.intraday"))
        from datetime import datetime
        from .session_calendar import NY, CLOSED

        if datetime.fromtimestamp(now, NY).year in CLOSED:
            topics.add("sessions.calendar")
        if fresh:
            topics.update(("btc.depth", "venue.latency"))
        signed = {
            v
            for v, in db.execute(
                "SELECT DISTINCT venue FROM signed_flow WHERE at BETWEEN ? AND ?",
                (now - 600, now),
            )
        }
        if signed:
            topics.update(("btc.aggressor_trades", "queue.bounds", "inventory.limits"))
            topics.update(v + ".aggressor_trades" for v in signed)
        if "equity_index.hourly" in topics:
            topics.add("equity_index.intraday")
        by_id = dict(db.execute("SELECT sid,count(*) FROM decisions GROUP BY sid"))
        answer["scenarios"] = {
            sid: {
                "missing_inputs": sorted(set(req) - topics),
                "decisions": by_id.get(sid, 0),
            }
            for sid, req in requirements().items()
        }
        answer["observed_scenario_ids"] = sorted(s for s, n in by_id.items() if s and n)
        answer["observed_scenario_count"] = len(answer["observed_scenario_ids"])
        answer["deferred_connector_ids"] = sorted(forward_stage.DEFERRED)
        answer["last_successful_tick"] = dict(
            db.execute("SELECT key,value FROM settings")
        ).get("last_successful_tick")
        answer["non_paper_cost_gate"] = {
            "state": "closed_no_verified_route",
            "max_fee_bps_per_side": monthly_screen.POLICY["cost_route"][
                "max_verified_fee_bps_per_side"
            ],
            "requires_positive_net_after_all_costs": True,
        }
        answer["monthly_screens"] = [
            dict(r)
            for r in db.execute(
                """
            SELECT month, json_extract(scope,'$[0]') AS sid, json_array_length(report,'$.signal_ids') AS matched,
            json_extract(report,'$.passed') AS passed FROM monthly_screen ORDER BY month DESC,scope"""
            )
        ]
        answer["last_adoption_batch"] = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM adoption_months ORDER BY cutoff DESC LIMIT 1"
            )
        ]
        answer["opening_stage"] = sorted(forward_stage.STAGE)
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
            for r in db.execute(
                """SELECT sid,event,policy,control,
            json_extract(detail,'$.better_choice') AS better_choice,json_extract(detail,'$.regret_bps') AS regret_bps,
            json_extract(prediction,'$.action') AS action,json_extract(detail,'$.lesson') AS lesson
            FROM outcomes JOIN decisions USING(seq) WHERE status='complete' ORDER BY learned_at DESC LIMIT 5"""
            )
        ]
        answer["latest_reviews"] = [
            {
                "model": row["id"],
                "scope": json.loads(row["scope"]),
                **json.loads(row["review"]),
            }
            for row in db.execute(
                "SELECT id,scope,review FROM models WHERE review IS NOT NULL ORDER BY born DESC,id LIMIT 10"
            )
        ]
    return answer


def run(
    db,
    command,
    captures,
    inbox,
    sizes,
    fees,
    clock=time.time,
    detail=False,
    *,
    staged=True,
):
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
            collect_prints(db, captures)
            # Closed hours recovered after downtime can warm up today's features.
            # Only the current clock below can issue a new decision.
            hours = db.execute(
                """
                SELECT ((at-1)/3600+1)*3600 AS closed FROM marks
                WHERE venue='coinbase' AND at<=?
                GROUP BY closed HAVING count(*)=60
                EXCEPT SELECT at FROM bars WHERE topic='btc.hourly'
                ORDER BY 1""",
                (now // 3600 * 3600,),
            ).fetchall()
            for (closed,) in hours:
                candle(db, captures, now, boundary, closed=closed)
            now = int(clock())
            if staged:
                monthly_screen.prepare_regime(db, now)
            ingest(
                db,
                inbox,
                now,
                boundary,
                deferred=forward_stage.DEFERRED if staged else (),
            )
            now = int(clock())
            state = btc.observations(db, now, sizes, fees)
            observe_prints(db, now, sizes, fees)
            fresh_venues = {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT venue FROM marks WHERE at BETWEEN ? AND ?",
                    (now - 600, now),
                )
            }
            if fresh_venues and state != "BTC_observed":
                state = "BTC_observed_without_synchronized_pair"
            if "coinbase" in fresh_venues:
                btc.cross_observations(db, now, sizes, fees)
                hourly_decisions(db, now, sizes, fees)
            if staged:
                forward_stage.observe(db, now, sizes, fees)
            forward_stage.settle(db, now)
            btc.settle(db, now)
            db.execute("DELETE FROM signed_flow WHERE at<?", (now - 2 * 86400,))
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
            db.execute("DELETE FROM print_minutes WHERE at<?", (now - 2 * 86400,))
            db.execute("DELETE FROM unavailable WHERE at<?", (now - 2 * 86400,))
            db.execute(
                "DELETE FROM capture_progress WHERE scanned_through<?",
                (now - 91 * 86400,),
            )
            db.execute("DELETE FROM bars WHERE at<?", (now - 91 * 86400,))
            db.execute(
                "DELETE FROM frames WHERE expires<? AND event NOT IN (SELECT event FROM windows)",
                (now - 2 * 86400,),
            )
        elif command == "train" and now > boundary:
            if staged:
                state = adoption.scheduled(db, now)
            else:
                state = train(db, now, legacy=True)
        else:
            state = (
                "armed_waiting_for_prospective_data" if now <= boundary else "status"
            )
        if command == "tick":
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('last_successful_tick',?)",
                (int(clock()),),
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
