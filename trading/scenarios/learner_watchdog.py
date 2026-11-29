"""Read learner health independently of writes to the capped research database."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

CAP = 1 << 30
ROOT = Path("/var/lib/swayz-continuous-learning")
MONITOR = Path("/var/lib/swayz-learning-watchdog")
WEBHOOK = Path("/etc/swayz/market-evidence.slack-webhook")


def inspect(path, now):
    size = path.stat().st_size
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    ) as db:
        rows = dict(db.execute("SELECT key,value FROM settings"))
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        checkpoints = db.execute(
            "SELECT max(scanned_through) FROM capture_progress"
        ).fetchone()[0]
        decisions = db.execute("SELECT count(*),max(seq) FROM decisions").fetchone()
        pending = db.execute(
            "SELECT count(*) FROM decisions d LEFT JOIN outcomes o USING(seq) WHERE o.seq IS NULL"
        ).fetchone()[0]
    return dict(
        at=now,
        last_tick=rows.get("last_successful_tick"),
        checkpoint=checkpoints,
        allocated_bytes=size,
        used_bytes=(pages - free) * page_size,
        cap_bytes=CAP,
        decisions=decisions[0],
        highwater=decisions[1] or 0,
        pending=pending,
    )


def send(path, message):
    address = path.read_text().strip()
    url = urlsplit(address)
    if (
        url.scheme != "https"
        or url.netloc != "hooks.slack.com"
        or not url.path.startswith("/services/")
    ):
        raise ValueError("Invalid Slack webhook destination")
    try:
        with urlopen(
            Request(
                address,
                data=json.dumps({"text": message}).encode(),
                headers={"Content-Type": "application/json"},
            ),
            timeout=10,
        ) as response:
            if response.status == 200 and response.read(32).strip() == b"ok":
                return
    except (HTTPError, URLError, OSError):
        pass
    raise RuntimeError("Learner alert delivery was not acknowledged")


def watch(path, directory, webhook, now):
    try:
        info = inspect(path, now)
        tick = info["last_tick"]
        issues = []
        if tick is None or not 0 <= now - tick <= 1200:
            issues.append("no successful learner tick in 20 minutes")
        if info["used_bytes"] >= CAP * 0.95:
            issues.append("research store at or above 95% of the cap")
        elif info["used_bytes"] >= CAP * 0.8:
            issues.append("research store at or above 80% of the cap")
        # Distinguish a successful empty tick from ongoing capture processing.
        if now > 1796083200 + 1800 and (
            info["checkpoint"] is None or not 0 <= now - info["checkpoint"] <= 1800
        ):
            issues.append("capture processing checkpoint is stale")
    except (OSError, sqlite3.Error) as exc:
        info = {"at": now}
        issues = ["learner database unreadable (" + type(exc).__name__ + ")"]
    history = directory / "growth.json"
    daily = json.loads(history.read_text()) if history.exists() else {}
    if "used_bytes" in info:
        daily[str(now // 86400)] = {
            "allocated": info["allocated_bytes"],
            "used": info["used_bytes"],
        }
        atomic(history, {k: v for k, v in daily.items() if int(k) >= now // 86400 - 31})
    marker = directory / "incident.json"
    old = json.loads(marker.read_text()) if marker.exists() else []
    if issues and issues != old:
        send(webhook, "Swayz Droplet 2 paper learner: " + ", ".join(issues))
        atomic(marker, issues)
    if not issues:
        marker.unlink(missing_ok=True)
    return dict(info, issues=issues)


def atomic(path, value):
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(value, sort_keys=True))
    tmp.replace(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database", type=Path, default=ROOT / "paper.sqlite3")
    p.add_argument("--state", type=Path, default=MONITOR)
    p.add_argument("--webhook", type=Path, default=WEBHOOK)
    args = p.parse_args()
    print(
        json.dumps(
            watch(args.database, args.state, args.webhook, int(time.time())),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
