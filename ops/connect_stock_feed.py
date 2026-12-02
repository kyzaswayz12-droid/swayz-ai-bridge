"""Validate paper credentials against IEX before installing them on the learner."""
import getpass
import importlib.util
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

UNIT = "swayz-multi-market-paper.timer"
SYMBOLS = "QQQ,SPY,GLD,SLV,USO,IEF"
ENV = Path("/etc/default/swayz-multi-market-paper")


def main():
    if os.geteuid() or subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode:
        raise SystemExit("Run as root on the learner with its hourly paper timer active.")
    key = getpass.getpass("Alpaca PAPER key ID (hidden): ").strip()
    secret = getpass.getpass("Alpaca PAPER secret (hidden): ").strip()
    if not key.startswith("PK") or not all(re.fullmatch(r"[A-Za-z0-9_-]+", s) for s in (key, secret)):
        raise SystemExit("Expected a paper key ID and secret. Existing configuration preserved.")
    req = Request("https://data.alpaca.markets/v2/stocks/quotes/latest?feed=iex&symbols=" + SYMBOLS,
                  headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    try:
        with urlopen(req, timeout=20) as response:
            quotes = json.load(response)["quotes"]
    except HTTPError as exc:
        raise SystemExit("IEX request returned HTTP " + str(exc.code) + ". Existing configuration preserved.")
    present = sorted(s for s in SYMBOLS.split(",") if (quotes.get(s) or {}).get("t"))
    if not present:
        raise SystemExit("No timestamped quotes returned. Existing configuration preserved.")
    if ENV.is_symlink():
        raise SystemExit("Unexpected environment file symlink.")
    old = ENV.read_text() if ENV.exists() else ""
    kept = [s for s in old.splitlines() if not re.match(r"^\s*(APCA_API_KEY_ID|APCA_API_SECRET_KEY)\s*=", s)]
    with tempfile.NamedTemporaryFile("w", dir=ENV.parent, delete=False) as tmp:
        tmp.write("\n".join([*kept, "APCA_API_KEY_ID=" + key, "APCA_API_SECRET_KEY=" + secret, ""]))
    os.replace(tmp.name, ENV)
    msg = "Swayz learner | Alpaca IEX authenticated | timestamped quotes: " + ", ".join(present) + " | configured for next scheduled observation"
    print(msg, flush=True)
    spec = importlib.util.spec_from_file_location("health", "/opt/swayz-health/report.py")
    health = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(health)
    health.send(health.WEBHOOK.read_text().strip(), msg)


if __name__ == "__main__":
    main()
