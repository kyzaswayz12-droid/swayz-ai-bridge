#!/usr/bin/env bash
set -euo pipefail

source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
install_root=/opt/swayz/market-evidence
captures=/var/lib/swayz-market-capture
evidence=/var/lib/swayz-market-evidence

systemctl is-active swayz-market-capture.service
test -d "$captures"
install -d -m 0700 "$install_root" "$evidence"
if [[ -e "$install_root/trading" ]]; then
    diff -qr -x __pycache__ "$source_root/trading" "$install_root/trading"
else
    cp -a "$source_root/trading" "$install_root/trading"
fi
cd "$install_root"
python3 -B -m trading.market_evidence "$captures" --destination "$evidence"
python3 -B - "$captures" "$evidence" <<'PY'
from pathlib import Path
import json
import sys
import time
from trading.btc_book_execution_study import grid, grid_summary
end = int(time.time()) // 300 * 300
rows = grid(Path(sys.argv[1]), end - 86400, end, 300)
summary = grid_summary(rows)
report = Path(sys.argv[2]) / f"preflight-{end}.json"
report.write_text(json.dumps({"summary": summary, "grid": rows}, allow_nan=False))
print(json.dumps(summary, indent=2))
if any(not item["counts"].get("filled") for item in summary.values()):
    print("Preflight found no fills for at least one venue/side. Evidence preservation can still run.", file=sys.stderr)
PY
install -m 0644 "$source_root/ops/swayz-market-evidence.service" /etc/systemd/system/
install -m 0644 "$source_root/ops/swayz-market-evidence.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now swayz-market-evidence.timer
systemctl start swayz-market-evidence.service
systemctl is-active swayz-market-evidence.timer
