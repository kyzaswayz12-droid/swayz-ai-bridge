#!/usr/bin/env bash
set -euo pipefail
umask 077
copy=swayz-market-evidence.timer
watchdog=swayz-market-evidence-watchdog
resume=swayz-evidence-rehearsal-resume
store=/var/lib/swayz-market-evidence
webhook=/etc/swayz/market-evidence.slack-webhook
mark="$store/slack-rehearsal-start"

case "${1:-}" in
start)
    if [[ ! -s "$webhook" ]]; then
        printf '%s\n' 'Slack webhook is missing. The copy timer remains active.' >&2
        exit 1
    fi
    systemctl is-active --quiet "$watchdog.timer"
    systemctl is-active --quiet "$copy"
    python3 - "$store" "$webhook" <<'PY'
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
store, webhook = map(Path, sys.argv[1:])
url = urlsplit(webhook.read_text().strip())
if url.scheme != "https" or url.netloc != "hooks.slack.com" or not url.path.startswith("/services/"):
    raise SystemExit("Configure a valid Slack webhook privately first")
heartbeats = (store / "copy-heartbeats").read_text().splitlines()
if not heartbeats or not 0 <= time.time() - int(heartbeats[-1]) <= 600:
    raise SystemExit("Require a healthy copy heartbeat within 10 minutes before the rehearsal")
PY
    systemd-run --quiet --unit="$resume" --on-active=27min /usr/bin/systemctl start "$copy"
    date +%s > "$mark"
    systemctl stop "$copy"
    printf '%s\n' 'Copy timer paused. Collector and watchdog stay active. Copy timer auto-resumes in 27 minutes.'
    ;;
status)
    test -s "$mark"
    journalctl -u "$watchdog.service" --since "@$(cat "$mark")" --no-pager -o short-iso
    systemctl list-timers --all "$copy" "$watchdog.timer" "$resume.timer" --no-pager --full
    ;;
restore)
    systemctl start "$copy"
    if systemctl is-active --quiet "$resume.timer"; then
        systemctl stop "$resume.timer"
    fi
    systemctl start swayz-market-evidence.service
    systemctl is-active "$copy"
    ;;
*)
    printf '%s\n' 'Usage: rehearse_market_evidence_alert.sh start|status|restore' >&2
    exit 2
    ;;
esac
