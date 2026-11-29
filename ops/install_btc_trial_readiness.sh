#!/usr/bin/env bash
set -euo pipefail
umask 077
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
release=${1:?Expected the exact staged commit SHA}
[[ "$release" =~ ^[0-9a-f]{40}$ ]]
trial=/opt/swayz/forward-paper-dip
audit=/opt/swayz/market-evidence
evidence=/var/lib/swayz-market-evidence
ledger=/var/lib/swayz-forward-dip/trial.sqlite3

cd "$source_root"
python3 -S -B -m unittest discover -s tests -p test_forward_paper_dip.py
for target in "$trial/trading/forward_paper_dip.py" "$audit/trading/forward_paper_dip.py" \
              "$audit/trading/btc_event_coverage.py" "$audit/trading/market_evidence.py"; do
    module=${target##*/}
    if cmp -s "trading/$module" "$target"; then
        continue
    fi
    case "$module" in
        forward_paper_dip.py) prior=312b3e41379f041de6d32f91dd4be9b89f412b0f ;;
        btc_event_coverage.py) prior=06c1a65aac10a643999542df0ed81d0cb786267e ;;
        market_evidence.py) prior=3c840a36e3d6ca26609ad24ac730df66efbfa43e ;;
    esac
    [[ $(git hash-object "$target") == "$prior" ]]
done

ntp=$(timedatectl show --property=NTPSynchronized --value)
printf 'NTP synchronized: %s\n' "$ntp"
systemctl list-timers --all 'swayz-forward-dip.timer' 'swayz-market-evidence*' --no-pager --full
systemctl show -p Persistent -p UnitFileState swayz-forward-dip.timer swayz-market-evidence.timer
python3 -S -B - "$ledger" "$evidence" "$release" "$ntp" <<'PY'
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from trading.forward_paper_dip import canonical, manifest, FIRST_SIGNAL

ledger, evidence = map(Path, sys.argv[1:3])
now = datetime.now(timezone.utc)
if now.timestamp() >= FIRST_SIGNAL:
    raise SystemExit("The first signal time has passed. Review the running trial before changing its code.")
with sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True) as db:
    armed = db.execute("SELECT rules FROM trial WHERE id=1").fetchone()
    if not armed or armed[0] != canonical(manifest()):
        raise SystemExit("Installed trial manifest differs from frozen manifest.")
    if db.execute("SELECT 1 FROM positions LIMIT 1").fetchone():
        raise SystemExit("Existing positions require an explicit deployment review.")
frozen_sha = sha256(armed[0].encode()).hexdigest()
if frozen_sha != "f6bb0117a0b44813c2d63b72f7a120e5d6196f240d95fb290dc553184debffc0":
    raise SystemExit("Frozen trial manifest hash differs.")
modules = ("forward_paper_dip", "market_evidence", "btc_event_coverage")
record = {
    "recorded_utc": now.isoformat(),
    "original_trial_revision": "e66f1f92d70131cf9370d7b9ede85ab4d490d013",
    "readiness_revision": sys.argv[3],
    "clock_ntp_synchronized": sys.argv[4] == "yes",
    "frozen_manifest_sha256": frozen_sha,
    "frozen_manifest": json.loads(armed[0]),
    "source_sha256": {name: sha256(Path(f"trading/{name}.py").read_bytes()).hexdigest() for name in modules},
}
target = evidence / f"trial-readiness-{sys.argv[3]}.json"
if not target.exists():
    with TemporaryDirectory(dir=evidence) as scratch:
        staged = Path(scratch) / target.name
        staged.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        os.replace(staged, target)
print(target)
PY
for target in "$trial/trading/forward_paper_dip.py" "$audit/trading/forward_paper_dip.py" \
              "$audit/trading/btc_event_coverage.py" "$audit/trading/market_evidence.py"; do
    module=${target##*/}
    stage=$(mktemp "${target%/*}/.readiness.XXXXXX")
    install -m 0644 "trading/$module" "$stage"
    mv -T "$stage" "$target"
done
printf '%s\n' 'BTC trial readiness update installed. Collector and timers kept running.'
