#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
test -d /var/lib/swayz-scenario-inbox
test -s /etc/default/swayz-multi-market-paper
target=/opt/swayz/cross-bars/trading/scenarios
install -d -m 0755 "$target"
install -m 0644 trading/scenarios/{session_calendar,cross_bar_collector,forward_rotation,yield_observer}.py "$target/"
install -m 0644 ops/swayz-{cross-bars,expanded-paper,yields}.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now swayz-cross-bars.timer swayz-expanded-paper.timer swayz-yields.timer
systemctl start swayz-cross-bars.service swayz-yields.service
journalctl -u swayz-cross-bars.service -n 5 --no-pager
