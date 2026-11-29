#!/usr/bin/env bash
set -euo pipefail
umask 022

if [[ $(id -u) != 0 ]]; then
    echo 'Run on Droplet 2 as root.' >&2
    exit 1
fi

source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
destination=/opt/swayz/forward-paper-dip
unit_dir=/etc/systemd/system
systemctl is-active --quiet swayz-market-capture.service
for path in "$destination" "$unit_dir/swayz-forward-dip.service" "$unit_dir/swayz-forward-dip.timer"; do
    if [[ -e "$path" || -L "$path" ]]; then
        echo "An existing trial is installed at $path." >&2
        exit 1
    fi
done

staging=$(mktemp -d /opt/swayz/.forward-dip.XXXXXX)
cleanup() {
    if [[ -n "$staging" ]]; then
        rm -rf -- "$staging"
    fi
}
trap cleanup EXIT
cp -R -- "$source_root/trading" "$staging/"
(cd "$staging" && /usr/bin/python3 -B -m trading.forward_paper_dip manifest > rules.json)
chmod 0755 "$staging"
systemd-analyze verify "$source_root/ops/swayz-forward-dip.service" "$source_root/ops/swayz-forward-dip.timer"
mv -T -- "$staging" "$destination"
staging=
for unit in swayz-forward-dip.service swayz-forward-dip.timer; do
    install -m 0644 "$source_root/ops/$unit" "$unit_dir/$unit"
done
systemctl daemon-reload
systemctl start swayz-forward-dip.service
systemctl enable --now swayz-forward-dip.timer
systemctl is-active swayz-forward-dip.timer
cd "$destination"
/usr/bin/python3 -B -m trading.forward_paper_dip status --database /var/lib/swayz-forward-dip/trial.sqlite3
