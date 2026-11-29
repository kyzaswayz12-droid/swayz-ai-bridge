#!/usr/bin/env bash
set -euo pipefail
umask 077
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
audit_root=/opt/swayz/market-evidence
cd "$source_root"
python3 -S -B -m unittest discover -s tests -p test_forward_paper_dip.py
python3 -S -B -m ops.rehearse_btc_ledger_crash
target="$audit_root/trading/btc_forward_execution_audit.py"
if ! cmp -s "trading/btc_forward_execution_audit.py" "$target"; then
    [[ $(git hash-object "$target") == 486d5c3325ad49b16acd69cb6a9dea9d771b8021 ]]
    stage=$(mktemp "$audit_root/trading/.fee-report.XXXXXX")
    install -m 0644 trading/btc_forward_execution_audit.py "$stage"
    mv -T "$stage" "$target"
fi
cd "$audit_root"
python3 -S -B -m trading.btc_forward_execution_audit /var/lib/swayz-forward-dip/trial.sqlite3
systemctl show -p Id -p Result -p ExecMainStatus -p ExecMainStartTimestamp -p ExecMainExitTimestamp \
    swayz-forward-dip.service swayz-market-evidence.service
systemctl list-timers --all 'swayz-forward-dip.timer' 'swayz-market-evidence*' --no-pager --full
journalctl -u swayz-market-evidence.service --since '-30 min' -o short-iso --no-pager | awk '/copied_pairs|evicted_before_copy|Finished/'
