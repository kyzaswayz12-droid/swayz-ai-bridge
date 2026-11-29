"""Save a baseline before the approved reboot or verify learner progress afterwards."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import time

from trading.scenarios.learner_watchdog import ROOT, MONITOR, inspect, atomic

UNITS = (
    "swayz-continuous-learning-tick.timer",
    "swayz-continuous-learning-train.timer",
    "swayz-learning-watchdog.timer",
)


def run(phase):
    path = ROOT / "paper.sqlite3"
    snap = inspect(path, int(time.time()))
    snap["boot"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    for unit in UNITS:
        for check in ("is-enabled", "is-active"):
            subprocess.run(["systemctl", check, "--quiet", unit], check=True)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("Learner database integrity check failed")
    file = MONITOR / "rehearsal-before.json"
    if phase == "before":
        if (
            not snap["last_tick"]
            or not 0 <= snap["at"] - snap["last_tick"] <= 1200
            or not snap["checkpoint"]
        ):
            raise RuntimeError(
                "Wait for a healthy tick and capture checkpoint before rehearsal"
            )
        atomic(file, snap)
    else:
        before = json.loads(file.read_text())
        boot_time = int(
            next(
                line.split()[1]
                for line in Path("/proc/stat").read_text().splitlines()
                if line.startswith("btime ")
            )
        )
        if (
            snap["boot"] == before["boot"]
            or not snap["last_tick"]
            or snap["last_tick"] < boot_time
        ):
            raise RuntimeError("Wait for a successful tick after an actual reboot")
        if (
            snap["highwater"] < before["highwater"]
            or not snap["checkpoint"]
            or snap["checkpoint"] <= max(before["checkpoint"], boot_time)
        ):
            raise RuntimeError(
                "Wait for a new finalized capture and retained decision history"
            )
        atomic(MONITOR / "rehearsal-after.json", snap)
    return snap


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("before", "after"))
    print(json.dumps(run(parser.parse_args().phase), sort_keys=True))
