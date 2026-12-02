"""Extend the existing learner Slack report with read-only connector observations."""
import json
import os
import runpy
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/opt/swayz-health/report.py")
PROGRAM = BASE.with_name("connector_health.py")
UNIT = "swayz-health-report.service"
DROP = Path("/etc/systemd/system") / (UNIT + ".d")
STATE = Path("/var/lib")
SYMBOLS = "AAPL AUD BTC ETH EUR GBP GLD IEF MSFT NVDA QQQ SLV SMH SOL SPY USO XLE XLF XRP".split()


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%d %b %H:%M UTC")


def bars(db):
    result = []
    for symbol in ("ETH-USD", "QQQ"):
        row = db.execute("SELECT at,received FROM bars WHERE topic=? ORDER BY at DESC LIMIT 1",
                         (symbol + ".hourly",)).fetchone()
        result.append(f"{symbol} closed {utc(row[0])}, received {utc(row[1])}" if row else f"{symbol} awaiting first bar")
    return " | ".join(result)


def rotation(db):
    row = db.execute("SELECT report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()
    if not row:
        return "awaiting first observation"
    report = json.loads(row[0])
    seen = [s for s in SYMBOLS if s in report["books"]]
    missing = [s for s in SYMBOLS if s not in seen]
    return (f'{utc(report["observed_at"])} | quotes {len(seen)}/{len(SYMBOLS)}: '
            + (", ".join(seen) or "none") + (" | absent: " + ", ".join(missing) if missing else ""))


def yields(db):
    result = []
    for series, label in (("DGS2", "2Y"), ("DGS10", "10Y")):
        row = db.execute("SELECT day,rate,received FROM yields WHERE series=? ORDER BY day DESC, received DESC LIMIT 1",
                         (series,)).fetchone()
        result.append(f"{label} {row[1]:g}% for {row[0]}, first seen {utc(row[2])}" if row else f"{label} awaiting first yield")
    return " | ".join(result)


def connector_lines(root=STATE):
    result = []
    for label, path, read in (
        ("Accepted hourly bars", "swayz-continuous-learning/paper.sqlite3", bars),
        ("Expanded paper portfolio", "swayz-expanded-paper/rotation.sqlite", rotation),
        ("Treasury yields", "swayz-yields/observations.sqlite", yields),
    ):
        try:
            with closing(sqlite3.connect((root / path).as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.execute("BEGIN")
                detail = read(db)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError):
            detail = "data unavailable"
        result.append(f"{label}: {detail}")
    return result


def evidence_lines(path=STATE / "swayz-paper-evidence/coverage.json"):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return ["Training coverage: awaiting evidence report"]
    lines = [f"Training coverage at {utc(data['at'])} | {len(data['catalogue'])} named scenarios | {data['trials']} paper comparisons | {data['shadow_models']} comparison model versions"]
    for r in data["leaders"]:
        screen = "passed" if r["monthly_screen"] else "pending"
        lines.append(f"#{r['id']} {r['name']}: {r['windows']}/120 windows, {r['dates']}/28 dates, monthly screen {screen}")
    # Rotate the complete roster over four regular reports to keep it readable on a phone.
    import time
    page = int(time.time())//900 % 4
    lines.append(f"Coverage page {page+1}/4 (decisions, incomplete, best-scope windows/dates)")
    for r in data["catalogue"][page*25:(page+1)*25]:
        score = max(r["scopes"], key=lambda s:min(1,s["windows"]/120)+min(1,s["dates"]/28), default={"windows":0,"dates":0})
        missing = " " + ",".join(r["missing"]) if r["missing"] else ""
        lines.append(f"#{r['id']} {r['name']} — {r['status']}{missing} ({r['decisions']}, {r['incomplete']}, {score['windows']}/{score['dates']})")
    switch = data["switch_comparison"]
    lines.append(f"Switch/hold/cash: {switch['paired']} comparable hourly observations, {switch['unavailable']} unpriced")
    return lines


def main():
    if socket.gethostname().split(".")[0] != "ubuntu-s-2vcpu-4gb-lon1":
        raise SystemExit("Run on the learner droplet.")
    health = runpy.run_path(str(BASE))
    if sys.argv[1:] == ["install"]:
        if os.geteuid() != 0:
            raise SystemExit("Run as the learner administrator.")
        health["write"](PROGRAM, Path(__file__).read_bytes(), 0o644)
        DROP.mkdir(mode=0o755, exist_ok=True)
        health["write"](DROP / "connector-health.conf",
                        f"[Service]\nExecStart=\nExecStart=/usr/bin/python3 -IB {PROGRAM} publish\n".encode(), 0o644)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "start", UNIT], check=True)
        print("Learner report updated. Check #swayz-health.")
    elif sys.argv[1:] == ["publish"]:
        message = "\n".join([health["report"]("learner"), *connector_lines(), *evidence_lines()])
        health["send"](health["WEBHOOK"].read_text().strip(), message)
    else:
        raise SystemExit("Use install or publish.")


if __name__ == "__main__":
    main()
