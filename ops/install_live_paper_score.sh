#!/usr/bin/env bash
set -euo pipefail
umask 022

if [[ $(id -u) != 0 ]]; then
    echo 'Run on the worker droplet as root.' >&2
    exit 1
fi

source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
destination=/opt/swayz/market-score
systemctl is-active --quiet swayz-market-capture.service
for path in "$destination" /etc/systemd/system/swayz-market-score.service /etc/systemd/system/swayz-market-score.timer; do
    if [[ -e "$path" || -L "$path" ]]; then
        echo "Review the existing scorer before replacing $path." >&2
        exit 1
    fi
done

staging=$(mktemp -d /opt/swayz/.market-score.XXXXXX)
trap 'if [[ -n "$staging" ]]; then rm -rf -- "$staging"; fi' EXIT
cp -R -- "$source_root/trading" "$staging/"
mkdir -p "$staging/ops/models"
install -m 0644 "$source_root/ops/models/btc_fill_fraction.json" "$staging/ops/models/"
(cd "$staging" && /usr/bin/python3 -B -m trading.live_paper_score --help >/dev/null)
chmod 0755 "$staging"
mv -T -- "$staging" "$destination"
staging=
for unit in swayz-market-score.service swayz-market-score.timer; do
    install -m 0644 "$source_root/ops/$unit" "/etc/systemd/system/$unit"
done
systemd-analyze verify /etc/systemd/system/swayz-market-score.{service,timer}
systemctl daemon-reload
systemctl start swayz-market-score.service
systemctl enable --now swayz-market-score.timer
systemctl is-active swayz-market-score.timer
journalctl -u swayz-market-score.service -n 8 --no-pager
