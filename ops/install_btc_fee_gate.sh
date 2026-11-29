#!/usr/bin/env bash
set -euo pipefail
umask 077
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
audit_root=/opt/swayz/market-evidence
cd "$source_root"
python3 -S -B -m unittest discover -s tests -p test_forward_paper_dip.py
target="$audit_root/trading/btc_forward_execution_audit.py"
if ! cmp -s "trading/btc_forward_execution_audit.py" "$target"; then
    [[ $(git hash-object "$target") == fce017981fc519b6ce9c5fc87b7c393d604ff3c1 ]]
    staged=$(mktemp "$audit_root/trading/.fee-gate.XXXXXX")
    install -m 0644 trading/btc_forward_execution_audit.py "$staged"
    mv -T "$staged" "$target"
fi
install -m 0700 "$source_root/ops/rehearse_market_evidence_alert.sh" "$audit_root/rehearse_market_evidence_alert.sh"
cd "$audit_root"
python3 -S -B -m trading.btc_forward_execution_audit /var/lib/swayz-forward-dip/trial.sqlite3 |
    python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["fee_sensitivity"], indent=2))'
