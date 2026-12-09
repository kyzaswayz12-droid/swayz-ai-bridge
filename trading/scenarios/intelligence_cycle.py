"""Opt-in daily research model cycle, isolated from existing trading policies."""
import sqlite3
from . import intelligence_registry as registry

DAY = 86400


def setup(db):
    registry.setup(db)
    db.execute("""CREATE TABLE IF NOT EXISTS intelligence_cycle(
        day INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL,
        models_created INTEGER NOT NULL)""")


def tick(db, now):
    """At most one successful cycle per UTC day; atomic even inside caller transaction."""
    setup(db)
    day = now // DAY
    last = db.execute("SELECT max(day) FROM intelligence_cycle").fetchone()[0]
    if last is not None and day <= last:
        return False
    db.execute("SAVEPOINT intelligence_daily_cycle")
    try:
        created = registry.refit(db, now)
        db.execute("INSERT INTO intelligence_cycle VALUES(?,?,?)", (day, now, len(created)))
        db.execute("RELEASE intelligence_daily_cycle")
    except BaseException:
        db.execute("ROLLBACK TO intelligence_daily_cycle")
        db.execute("RELEASE intelligence_daily_cycle")
        raise
    return True


def report(db, now):
    last = db.execute("""SELECT observed_at,models_created FROM intelligence_cycle
        WHERE observed_at<=? ORDER BY day DESC LIMIT 1""",(now,)).fetchone()
    count = db.execute("SELECT count(*) FROM intelligence_models WHERE cutoff<=?",(now,)).fetchone()[0]
    return dict(state="research_only", last_cycle_at=last[0] if last else None,
                created_last_cycle=last[1] if last else None, stored_models=count,
                automatic_refit_enabled=True, promotion_eligible=False,
                model_evaluation=registry.review(db,now) if count else [])
