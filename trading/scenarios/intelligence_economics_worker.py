"""Isolated economics archive worker. No settlement, training or trading.

The command line entry point is deliberately restricted to a dedicated state
directory and independently authorised release. Faults latch on disk.
"""
import argparse
import json
import fcntl
import os
import re
import shutil
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path
from . import intelligence_execution_archive as archive
from . import intelligence_economics_release as release_integrity

MAX_DB_BYTES=256*1024*1024
MIN_FREE_BYTES=1024*1024*1024
BATCH=1000
STATE=Path("/var/lib/swayz-economics")
CONFIG=Path("/etc/swayz-economics")
RESEARCH=Path("/var/lib/swayz-intelligence/research.sqlite")
SOURCE=Path("/var/lib/swayz-continuous-learning/paper.sqlite3")
SHA=re.compile(r"[0-9a-f]{40}")


def readonly(path):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def approved(config,release_dir):
    marker=config/"approved-archive"
    release=release_dir/"RELEASE_SHA"
    if (config/"STOP").exists():
        raise ValueError("emergency stop")
    for p in (marker,release):
        info=p.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode & 0o022:
            raise ValueError("untrusted approval or release marker")
    a=marker.read_text().strip()
    r=release.read_text().strip()
    if not SHA.fullmatch(a) or a!=r:
        raise ValueError("release approval mismatch")
    return r


def verify_release(config,release_dir,revision):
    marker=config/"approved-manifest-sha256"
    info=marker.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode & 0o022:
        raise ValueError("untrusted manifest approval")
    return release_integrity.verify(release_dir,release_dir/"RELEASE_MANIFEST.json",revision,marker.read_text().strip())


def latch(state,reason):
    # Preserve first fault. No automatic reset and no source writes.
    p=state/"FAULT"
    try:
        with p.open("x") as f:
            json.dump(dict(at=int(time.time()),reason=str(reason)[:500]),f)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        pass
    sync_directory(state)


def sync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sizes(state):
    return sum(p.stat().st_size for p in state.iterdir() if p.is_file())


def run(state,config,release_dir,research,source):
    # Serialize manual and scheduled invocations as well as systemd starts.
    with (state/"worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(state="busy",promotion_eligible=False)
        return locked_run(state,config,release_dir,research,source)


def arm_or_tick(research,source,dst,revision,now):
    """Arm once from the upstream highwater; never admit pre-arm history."""
    archive.guard(research,source,dst)
    tables={r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables:
        with dst:
            dst.execute("BEGIN IMMEDIATE")
            archive.setup(dst)
            row=research.execute("SELECT seq,observed_at,payload,digest FROM intelligence_inputs ORDER BY seq DESC LIMIT 1").fetchone()
            cursor=row[0] if row else 0
            if row:
                seq,at,raw,ih=row
                if at>now or archive.digest([seq,at,json.loads(raw)])!=ih:
                    raise ValueError("invalid initial research anchor")
                dst.execute("INSERT INTO execution_registration_anchor VALUES(1,?,?)",(seq,ih))
            dst.execute("INSERT INTO execution_registration_cursor VALUES(1,?)",(cursor,))
            dst.execute("""CREATE TABLE execution_trial(id INTEGER PRIMARY KEY CHECK(id=1),
                revision TEXT NOT NULL, started INTEGER NOT NULL, initial_cursor INTEGER NOT NULL)""")
            dst.execute("INSERT INTO execution_trial VALUES(1,?,?,?)",(revision,now,cursor))
            for op in ("UPDATE","DELETE"):
                dst.execute(f"""CREATE TRIGGER execution_trial_{op.lower()} BEFORE {op} ON execution_trial
                    BEGIN SELECT RAISE(ABORT,'immutable trial boundary'); END""")
            dst.execute("""CREATE TRIGGER execution_trial_duplicate BEFORE INSERT ON execution_trial
                WHEN EXISTS(SELECT 1 FROM execution_trial) BEGIN SELECT RAISE(ABORT,'immutable trial boundary'); END""")
        return dict(state="armed",registered=0,started=now,initial_cursor=cursor)
    if "execution_trial" not in tables:
        raise ValueError("unarmed existing archive; preserve and review")
    trial=dst.execute("SELECT revision,started,initial_cursor FROM execution_trial WHERE id=1").fetchone()
    if trial is None or trial[0]!=revision or now<trial[1]:
        raise ValueError("archive trial identity or clock mismatch")
    cursor=dst.execute("SELECT seq FROM execution_registration_cursor WHERE id=1").fetchone()
    if cursor is None or cursor[0]<trial[2]:
        raise ValueError("archive trial cursor regressed")
    return dict(archive.tick(research,source,dst,now,limit=BATCH),state="completed")


def locked_run(state,config,release_dir,research,source):
    if (state/"FAULT").exists():
        return dict(state="fault_latched",promotion_eligible=False)
    if (config/"STOP").exists():
        return dict(state="stopped",promotion_eligible=False)
    revision=approved(config,release_dir)
    verify_release(config,release_dir,revision)
    dest=state/"archive.sqlite"
    # A durable in-flight marker survives SIGKILL, OOM or host interruption.
    # An interrupted cycle requires operator review, not automatic retry.
    inflight=state/"IN_FLIGHT"
    if inflight.exists():
        latch(state,"previous archive cycle interrupted")
        return dict(state="fault_latched",promotion_eligible=False)
    with inflight.open("x") as f:
        f.write(revision+"\n")
        f.flush()
        os.fsync(f.fileno())
    sync_directory(state)
    try:
        if dest.is_symlink() or any(dest.exists() and dest.samefile(p) for p in (research,source)):
            raise ValueError("destination aliases source")
        if sizes(state)>=MAX_DB_BYTES:
            raise ValueError("archive storage limit")
        if shutil.disk_usage(state).free<MIN_FREE_BYTES+MAX_DB_BYTES:
            raise ValueError("archive disk headroom limit")
        with closing(readonly(research)) as r, closing(readonly(source)) as s:
            tables={x[0] for x in r.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "fast_capture_fault" not in tables or r.execute("SELECT 1 FROM fast_capture_fault WHERE id=1").fetchone():
                raise ValueError("upstream capture continuity unavailable")
            with closing(sqlite3.connect(dest,timeout=2)) as d:
                page=d.execute("PRAGMA page_size").fetchone()[0]
                cap=d.execute("PRAGMA max_page_count="+str(MAX_DB_BYTES//page)).fetchone()[0]
                if cap*page>MAX_DB_BYTES:
                    raise ValueError("archive already exceeds page limit")
                # Recheck release approval at the write boundary.
                if approved(config,release_dir)!=revision:
                    raise ValueError("approval changed")
                result=arm_or_tick(r,s,d,revision,int(time.time()))
        inflight.unlink()
        sync_directory(state)
        return dict(result,revision=revision,
            state_bytes=sizes(state),promotion_eligible=False)
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,ArithmeticError) as exc:
        latch(state,exc)
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    release=Path(__file__).resolve().parents[2]
    print(json.dumps(run(STATE,CONFIG,release,RESEARCH,SOURCE),allow_nan=False))


if __name__=="__main__":
    main()
