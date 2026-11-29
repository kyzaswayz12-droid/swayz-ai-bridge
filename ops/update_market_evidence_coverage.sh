#!/usr/bin/env bash
set -euo pipefail
umask 077
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
install_root=/opt/swayz/market-evidence
systemctl is-enabled swayz-market-evidence.timer
systemctl is-active swayz-market-evidence.timer
(cd "$source_root" && python3 -I -S -B -c 'import sys; from pathlib import Path; from tempfile import TemporaryDirectory; sys.path.insert(0, "."); from trading.market_evidence import grid; tmp = TemporaryDirectory(); grid(Path(tmp.name), 0, 1, 1)')
if ! cmp -s "$source_root/trading/market_evidence.py" "$install_root/trading/market_evidence.py"; then
    [[ $(git hash-object "$install_root/trading/market_evidence.py") == 8d890cfca19d08503ee6906903da914fc0d8c6de ]]
fi
for module in btc_event_coverage market_evidence_watchdog market_evidence; do
    target=$(mktemp "$install_root/trading/.coverage.XXXXXX")
    install -m 0644 "$source_root/trading/$module.py" "$target"
    mv -T "$target" "$install_root/trading/$module.py"
done
install -m 0644 "$source_root/ops/swayz-market-evidence-watchdog.service" /etc/systemd/system/
install -m 0644 "$source_root/ops/swayz-market-evidence-watchdog.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl start swayz-market-evidence.service
systemctl enable --now swayz-market-evidence-watchdog.timer
systemctl list-timers --all 'swayz-market-evidence*' --no-pager --full
if [[ ! -s /etc/swayz/market-evidence.slack-webhook ]]; then
    echo 'Slack alert destination is unconfigured. Set the Droplet 2 webhook file to enable delivery.'
fi
