"""Read-only host preflight. No installation, service starts or approval writes."""
import argparse
import importlib.metadata
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from contextlib import closing

SOURCE=Path("/var/lib/swayz-continuous-learning/paper.sqlite3")
OBSERVER=Path("/var/lib/swayz-paper-evidence/evidence.sqlite")
DEST=Path("/var/lib/swayz-intelligence/research.sqlite")


def inspect_db(path, required):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            missing={}
            for table,columns in required.items():
                present={r[1] for r in db.execute("PRAGMA table_info("+table+")")}
                absent=sorted(set(columns)-present)
                if absent:
                    missing[table]=absent
            return dict(state="schema_compatible" if not missing else "schema_mismatch",missing=missing)
    except (sqlite3.Error,OSError):
        return dict(state="unavailable")


def host():
    mem=None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                mem=int(line.split()[1])*1024
                break
    except (OSError,ValueError,IndexError):
        pass
    versions={}
    for name in ("numpy","scikit-learn","pandas"):
        try:
            versions[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name]=None
    return dict(python=sys.version.split()[0],sqlite=sqlite3.sqlite_version,
                available_memory_bytes=mem,cpu_count=os.cpu_count(),
                disk_free_bytes=shutil.disk_usage("/var/lib").free,dependencies=versions)


def verify_units(directory):
    binary=shutil.which("systemd-analyze")
    if not binary:
        return dict(state="unavailable")
    names=[directory/f"swayz-intelligence-{mode}.{ext}"
           for mode in ("capture","settle","train") for ext in ("service","timer")]
    if not all(p.is_file() for p in names):
        return dict(state="missing_units")
    try:
        result=subprocess.run([binary,"verify",*map(str,names)],capture_output=True,
                              text=True,timeout=30,check=False)
        return dict(state="passed" if result.returncode==0 else "failed",
                    returncode=result.returncode,diagnostics=result.stderr[-4000:])
    except (OSError,subprocess.TimeoutExpired):
        return dict(state="unavailable")


def report(units):
    source=inspect_db(SOURCE,{"decisions":("seq","sid","scope","issued","entry","due","event","features","plan","prediction","candidate","incumbent")})
    observer=inspect_db(OBSERVER,{"trials":("seq","sid","scope","issued","entry","due","venue","quantity","fee","context","result"),
                                 "trade_lessons":("seq","detail")})
    distinct=len({p.resolve() for p in (SOURCE,OBSERVER,DEST)})==3
    try:
        existing=[p for p in (SOURCE,OBSERVER,DEST) if p.exists()]
        distinct=distinct and not any(a.samefile(b) for i,a in enumerate(existing) for b in existing[i+1:])
    except OSError:
        distinct=False
    return dict(source=source,observer=observer,paths_distinct=distinct,host=host(),
                units=verify_units(units),
                approval_files_present=[name for name in ("capture","settlement","training")
                    if Path("/etc/swayz-intelligence/approved-"+name).exists()],
                activation_authorized=False,service_liveness_verified=False,
                workload_capacity_verified=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("units",type=Path)
    args=parser.parse_args()
    print(json.dumps(report(args.units),indent=2,allow_nan=False))
