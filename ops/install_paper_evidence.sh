#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
test "$(hostname -s)" = ubuntu-s-2vcpu-4gb-lon1
test -x /opt/swayz/continuous-learning/.venv/bin/python
test -f /opt/swayz-health/report.py
root=/opt/swayz
rev=$(git rev-parse HEAD)
target="$root/paper-evidence-$rev"
exec 9>/run/lock/swayz-paper-evidence-install.lock
flock -x 9
if ! test -d "$target"; then
    tmp=$(mktemp -d "$root/paper-evidence-XXXXXXXX")
    cp -R trading "$tmp/"
    chmod 755 "$tmp"
    mv -T "$tmp" "$target"
fi
ln -sfnT "$target" "$root/paper-evidence.next"
mv -Tf "$root/paper-evidence.next" "$root/paper-evidence"
install -m 0644 ops/swayz-paper-evidence.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl start swayz-paper-evidence.service
systemctl enable --now swayz-paper-evidence.timer
python3 -IB ops/connector_health.py install
