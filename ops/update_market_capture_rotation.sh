#!/usr/bin/env bash
set -euo pipefail
umask 022

if [[ $(id -u) != 0 ]]; then
    echo 'Run on Droplet 2 as root.' >&2
    exit 1
fi
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
capture_root=/opt/swayz/market-capture/trading
score_root=/opt/swayz/market-score/trading
capture_files=(live_market_capture.py capture_storage.py depth_replay.py)
score_files=(live_paper_score.py depth_replay.py)

systemctl is-active --quiet swayz-market-capture.service
systemctl is-active --quiet swayz-market-score.timer
backup=$(mktemp -d /opt/swayz/market-rotation-backup.XXXXXX)
mkdir "$backup/capture" "$backup/score"
for file in "${capture_files[@]}"; do
    cp -p -- "$capture_root/$file" "$backup/capture/"
done
for file in "${score_files[@]}"; do
    cp -p -- "$score_root/$file" "$backup/score/"
done

rollback() {
    local status=$?
    trap - ERR
    systemctl stop swayz-market-score.timer swayz-market-score.service swayz-market-capture.service || true
    cp -p -- "$backup"/capture/* "$capture_root/" || true
    cp -p -- "$backup"/score/* "$score_root/" || true
    systemctl start swayz-market-capture.service swayz-market-score.timer || true
    echo "Rotation update failed. Restored files from $backup." >&2
    exit "$status"
}
trap rollback ERR
systemctl stop swayz-market-score.timer swayz-market-score.service swayz-market-capture.service
for file in "${capture_files[@]}"; do
    install -m 0644 "$source_root/trading/$file" "$capture_root/$file"
done
for file in "${score_files[@]}"; do
    install -m 0644 "$source_root/trading/$file" "$score_root/$file"
done
(cd "$capture_root/.." && .venv/bin/python -B -m trading.live_market_capture --help >/dev/null)
(cd "$score_root/.." && /usr/bin/python3 -B -m trading.live_paper_score --help >/dev/null)
systemctl start swayz-market-capture.service swayz-market-score.timer
systemctl is-active swayz-market-capture.service swayz-market-score.timer
trap - ERR
echo "Rotation update installed. Backup at $backup"
