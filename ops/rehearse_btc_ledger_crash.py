"""Kill the real entry writer mid-transaction using a disposable paper ledger."""
from contextlib import closing
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

from trading.forward_paper_dip import FIRST_SIGNAL, HOUR, connect, tick


def signal_true(_):
    return True, {}


def no_books(*args, **kwargs):
    return {}, {}


def kill_writer(ledger):
    with closing(connect(ledger)) as db:
        def crash():
            import os
            os.kill(os.getpid(), signal.SIGKILL)
        db.create_function("crash_writer", 0, crash)
        db.execute("CREATE TEMP TRIGGER kill_entry AFTER INSERT ON positions BEGIN SELECT crash_writer(); END")
        tick(db, ledger.parent, FIRST_SIGNAL + 35, signal_true, no_books)


def rehearse():
    with TemporaryDirectory() as tmp:
        ledger = Path(tmp) / "trial.sqlite3"
        with closing(connect(ledger)) as db:
            journal = db.execute("PRAGMA journal_mode").fetchone()[0]
            sync = db.execute("PRAGMA synchronous").fetchone()[0]
        child = subprocess.run([sys.executable, "-B", "-m", "ops.rehearse_btc_ledger_crash", str(ledger)],
                               check=False)
        if child.returncode != -signal.SIGKILL:
            raise RuntimeError(f"Writer did not reach the crash trigger: {child.returncode}")
        with closing(connect(ledger)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            for table in ("positions", "decisions", "attempts"):
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            tick(db, ledger.parent, FIRST_SIGNAL + 95, signal_true, no_books)
            tick(db, ledger.parent, FIRST_SIGNAL + 155, signal_true, no_books)
            assert db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 1
            rows = db.execute("SELECT decision,entry_at,state FROM positions").fetchall()
            assert len(rows) == 2
            assert all(entry - decision == HOUR and state == "pending" for decision, entry, state in rows)
        print(f"SIGKILL recovery PASS | integrity=ok | journal_mode={journal} synchronous={sync} | 1 decision, 2 pending venue entries, 3600s lag")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        kill_writer(Path(sys.argv[1]))
    else:
        rehearse()
