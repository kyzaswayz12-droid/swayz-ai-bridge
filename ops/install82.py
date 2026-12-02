"""Install the reviewed, paper-only hourly collector on the enrolled learner."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from urllib.request import urlopen

PIN = "e6174f3bef11602076e13394e71a4d29c118b356"
PREFIX = "https://raw.githubusercontent.com/kyzaswayz12-droid/swayz-ai-bridge/" + PIN + "/"
FILES = {'trading/__init__.py': '44ed3a2659d7703dd58bf2492edef8bb7ec1a159ab2c08252728168d45cb58f3', 'trading/scenarios/__init__.py': 'f5edf71bad866f827bff17c2efb5fab0a264ac477b746c3a6e7d464014d3f69d', 'trading/scenarios/session_calendar.py': '9174dc242654968994d81e3f13f7884151145d0140520b10cde8343b4aa41458', 'trading/scenarios/forward_rotation.py': '2ee2b6c086ec97005a64142fa7e74f3fc99eb74e600a96d93f3d1629af689fe2', 'ops/swayz-multi-market-paper.timer': 'bd6b6b56250a107c7219ec790cd6a5c1e1deab985acb09a2f396bef84ef46ff2', 'ops/swayz-multi-market-paper.service': 'b47d73ece8a91744c5ba5956ffed3b66b076f573ff58cf7e08acd684a140a3f7'}
UNIT = "swayz-multi-market-paper"
RUNNER = Path("/opt/swayz-project-tests/tests.py")
APP = Path("/opt/swayz/multi-market-paper")
UNITS = Path("/etc/systemd/system")


def verified(path, digest):
    return hashlib.sha256(path.read_bytes()).hexdigest() == digest


def install():
    if os.geteuid() or not verified(RUNNER, "3a6f2096bd717fa26321188ed760549f220d64218a7a3d9896160ffcab643ae7"):
        raise SystemExit("Run as root on the enrolled learner.")
    spec = importlib.util.spec_from_file_location("installed_tests", RUNNER)
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    if monitor.role_on_host() != "learner":
        raise SystemExit("This installer requires the learner droplet.")
    with tempfile.TemporaryDirectory() as directory:
        staged = []
        for name, digest in FILES.items():
            destination = UNITS / Path(name).name if name.startswith("ops/") else APP / name
            if destination.is_symlink() or (destination.exists() and not verified(destination, digest)):
                raise SystemExit("Existing file differs: " + str(destination))
            src = Path(directory) / name
            src.parent.mkdir(parents=True, exist_ok=True)
            with urlopen(PREFIX + name, timeout=30) as response:
                src.write_bytes(response.read())
            if not verified(src, digest):
                raise SystemExit("Checksum mismatch: " + name)
            staged.append((src, destination))
        for src, destination in staged:
            if destination.exists():
                continue
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
                temp.write(src.read_bytes())
            os.chmod(temp.name, 0o644)
            os.replace(temp.name, destination)
    def ctl(*args):
        subprocess.run(["systemctl", *args], check=True)
    ctl("daemon-reload")
    ctl("enable", "--now", UNIT + ".timer")
    ctl("start", UNIT + ".service")
    ctl("is-active", "--quiet", UNIT + ".timer")
    dbfile = "/var/lib/" + UNIT + "/rotation.sqlite"
    with sqlite3.connect("file:" + dbfile + "?mode=ro", uri=True) as db:
        report = json.loads(db.execute("SELECT report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()[0])
    age = time.time() - report["observed_at"]
    if not 0 <= age < 3600:
        raise SystemExit("Timer active, fresh observation pending.")
    markets = sorted(report["books"])
    message = ("Swayz deployment | learner | PR 82 | " + PIN + " | hourly paper timer active | "
               + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(report["observed_at"]))
               + " | fresh books: " + (", ".join(markets) or "none; feed check needed"))
    print(message, flush=True)
    monitor.notify(message)


if __name__ == "__main__":
    os.umask(0o022)
    with open("/run/lock/swayz-install-multi-market.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        install()
