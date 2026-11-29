#!/usr/bin/env bash
set -euo pipefail
umask 022

if [[ $(id -u) != 0 ]]; then
    echo 'Run the installer as root on the worker droplet.' >&2
    exit 1
fi

source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
destination=/opt/swayz/market-capture
unit=swayz-market-capture.service
unit_path=/etc/systemd/system/$unit

if [[ -e "$destination" || -L "$destination" || -e "$unit_path" || -L "$unit_path" ]] ||
   systemctl cat "$unit" >/dev/null 2>&1; then
    echo 'An existing market collector installation needs to be reviewed before replacement.' >&2
    exit 1
fi

mkdir -p /opt/swayz
staging=$(mktemp -d /opt/swayz/.market-capture.XXXXXX)
trap 'if [[ -n "$staging" ]]; then rm -rf -- "$staging"; fi' EXIT
cp -R -- "$source_root/trading" "$source_root/requirements-market-capture.txt" "$staging/"
python3 -m venv "$staging/.venv"
"$staging/.venv/bin/python" -m pip install -r "$staging/requirements-market-capture.txt"
(cd "$staging" && .venv/bin/python -B -m trading.live_market_capture --help >/dev/null)
chmod 0755 "$staging"
mv -T -- "$staging" "$destination"
staging=
install -m 0644 "$source_root/ops/$unit" "$unit_path"
systemd-analyze verify "$unit_path"
systemctl daemon-reload
systemctl enable --now "$unit"
systemctl is-active "$unit"
journalctl -u "$unit" -n 12 --no-pager
