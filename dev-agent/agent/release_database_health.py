"""Read-only diagnostic; never creates ledgers or changes emergency stop."""
import os
import sqlite3
import stat
from pathlib import Path

SCHEMAS={
    "replay":{"control_nonces":{"nonce","seen_at"}},
    "stop":{"agent_control":{"id","stopped"},"stop_generation":{"id","generation"}},
    "journal":{"worker_jobs":{"job_id","state","updated_utc","exit_code","result_excerpt"}},
}

def inspect_ledger(path,role,*,service_uid):
    if role not in SCHEMAS or type(service_uid) is not int or service_uid<=0:
        raise PermissionError("Invalid ledger policy")
    path=Path(path)
    if not path.is_absolute() or path.resolve()!=path:
        raise PermissionError("Pinned ledger required")
    info=path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=service_uid or info.st_mode&0o077:
        raise PermissionError("Private service ledger required")
    # mode=ro observes SQLite's current view including WAL, not an immutable
    # snapshot that might miss recent commits. SQLite may use shared-memory
    # coordination; this probe performs no database record writes.
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        for table,columns in SCHEMAS[role].items():
            found={row[1] for row in db.execute("PRAGMA table_info("+table+")")}
            if not columns<=found:
                raise PermissionError("Required ledger schema missing")
        result={"role":role,"readable":True}
        if role=="stop":
            row=db.execute("SELECT stopped FROM agent_control WHERE id=1").fetchone()
            generation=db.execute("SELECT generation FROM stop_generation WHERE id=1").fetchone()
            if row is None or row[0] not in (0,1) or generation is None or type(generation[0]) is not int or generation[0]<0:
                raise PermissionError("Stop state unavailable")
            result.update(stopped=bool(row[0]),generation=generation[0])
        return result
    finally:
        db.close()

def worker_ledgers(paths,*,service_uid):
    if set(paths)!=set(SCHEMAS) or len(set(map(str,paths.values())))!=len(SCHEMAS):
        raise PermissionError("Three distinct pinned ledgers required")
    return {role:inspect_ledger(paths[role],role,service_uid=service_uid) for role in SCHEMAS}
