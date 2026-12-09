"""Opt-in research ledger adapter; never writes to the source or frozen portfolios."""
import json
from . import intelligence_evidence as evidence


def setup(db):
    evidence.setup(db)
    db.execute("""CREATE TABLE IF NOT EXISTS intelligence_admission(
        seq INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL, reason TEXT NOT NULL)""")


def observe_decision(db, decision, now):
    """Call at original research enrolment, not from a historical backfill."""
    seq = decision["seq"]
    if db.execute("SELECT 1 FROM intelligence_admission WHERE seq=?", (seq,)).fetchone():
        return
    accepted = evidence.capture(db, decision, now)
    db.execute("INSERT INTO intelligence_admission VALUES(?,?,?)",
               (seq, now, "captured" if accepted else "outside_pre_entry_window"))


def observe_settlements(db, now):
    """Finalize only captured decisions whose paper trial and lesson are complete."""
    rows = db.execute("""SELECT t.seq,t.result,t.fee,l.detail
        FROM intelligence_inputs i JOIN trials t USING(seq)
        JOIN trade_lessons l USING(seq)
        LEFT JOIN intelligence_outcomes o USING(seq)
        WHERE o.seq IS NULL AND t.result IS NOT NULL AND l.detail IS NOT NULL
        ORDER BY t.seq""").fetchall()
    for seq, result, fee, detail in rows:
        evidence.settle(db, seq, now, json.loads(result), json.loads(detail), fee)


def report(db, now):
    admissions = dict(db.execute("""SELECT reason,count(*) FROM intelligence_admission
        WHERE observed_at<=? GROUP BY reason""", (now,)))
    counts = evidence.counts(db, now)
    settled = sum(counts["enter"].values())
    return dict(admissions=admissions, settled=settled,
                pending=admissions.get("captured", 0)-settled,
                outcomes=counts, training_enabled=False,
                fee_provenance="configured paper rates only")
