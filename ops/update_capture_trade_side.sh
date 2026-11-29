#!/usr/bin/env bash
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")/.." && pwd)
dest=/opt/swayz/market-capture/trading/live_market_capture.py
unit=swayz-market-capture.service
test "$(id -u)" = 0
test -f "$dest"
if cmp -s "$src/trading/live_market_capture.py" "$dest"; then exit 0; fi
# Only the pinned predecessor may be upgraded. Preserve local collector customizations.
current=$(git hash-object "$dest")
expected=6872c0d3a2065c39d4b1922de2cebfbfcacf97fe
test "$current" = "$expected" || { echo "Collector differs from the tested predecessor" >&2; exit 1; }
backup=$(mktemp /opt/swayz/market-capture/.trade-side-backup.XXXXXX)
cp -p "$dest" "$backup"
replace=$(mktemp /opt/swayz/market-capture/trading/.trade-side.XXXXXX)
install -m 0644 "$src/trading/live_market_capture.py" "$replace"
mv -f "$replace" "$dest"
if ! (cd /opt/swayz/market-capture && .venv/bin/python -Bm trading.live_market_capture --help >/dev/null) ||
   ! systemctl restart "$unit" || ! systemctl is-active --quiet "$unit"; then
    cp -p "$backup" "$dest"
    systemctl restart "$unit"
    exit 1
fi
