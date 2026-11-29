# BTC/USD promotion gate and operational closeout

Registered 29 November 2026. Promotion is closed at the current 0.001 BTC size. Reopen consideration only when a verifiable account-specific route can deliver fees of about 17 bps per side or less at that intended size and liquidity, with spread, slippage and any funding assessed separately. Passing this fee gate permits further evaluation. December paper P&L cannot override the gate. The 17 bps reference fee ceiling uses the development sample's +40.08 bps mean gross per priced trade. The registration defines how each new replay recomputes its period fee ceilings. The historical absolute break-even remains about 21 bps per side at 3 bps other friction. Preserve the frozen 26 bps round-trip calculation under the report label High-volume-tier assumption. The separately scored public entry tier remains the base economic sensitivity.

The controlling dated decision, fee formula and candidate replay requirements are recorded in the [December trial registration](btc_december_trial_readiness.md).

A passive strategy needs an attainable maker fee within the budget before a promotion study. Preserve the passive capture for execution research. Any separate lower-fee instrument study needs instrument-specific data, funding at each settlement over the 72-hour hold, and the full cost comparison. Depth at size requires time-matched order-book sweeps. Volume thresholds cannot be treated as approval to increase position sizes.

## Checks on Droplet 2

### Nightly checksum

On 30 November after the scheduled copy and nightly checksum have run, validate the manifest from the evidence store.

```bash
cd /var/lib/swayz-market-evidence && test -s capture-2026-11-29.sha256 && sha256sum -c --quiet capture-2026-11-29.sha256 && echo 'Nightly capture checksum verified'
```

### Reboot rehearsal

Operator rehearsal window is 3 December 2026 at 12:00 UTC. A reminder is scheduled. The reboot is performed manually from the reconnectable console. Use a reconnectable console and start just before the five-minute boundary so the copy timer has a scheduled tick to catch up. Mark the planned gap before rebooting.

```bash
date +%s > /var/lib/swayz-market-evidence/december-reboot-start && systemctl reboot
```

Immediately after reconnecting, check collector, NTP, timer persistence, service exit timestamps, and positive copy counts. Match the activation timestamp to the boot and the missed timer boundary. A future scheduled run alone does not verify catch-up.

```bash
timedatectl show -p NTPSynchronized --value
systemctl is-active swayz-market-capture.service swayz-forward-dip.timer swayz-market-evidence.timer swayz-market-evidence-watchdog.timer
systemctl list-timers --all 'swayz-forward-dip.timer' 'swayz-market-evidence*' --no-pager --full
journalctl -b -u swayz-market-evidence.service -o short-iso --no-pager | awk '/Starting|copied_pairs|evicted_before_copy|Finished/'
```

After at least 15 minutes of new capture, score the raw windows at the reboot marker. This intentionally does not write a trial signal or trade. A gap that breaches the registered feed thresholds should fail.

```bash
cd /opt/swayz/market-evidence && python3 -B -c 'import json, sqlite3; from pathlib import Path; from trading.btc_event_coverage import coverage; root=Path("/var/lib/swayz-market-evidence"); at=int((root/"december-reboot-start").read_text()); db=sqlite3.connect("file:/var/lib/swayz-forward-dip/trial.sqlite3?mode=ro",uri=True); print("Ledger integrity:", db.execute("PRAGMA integrity_check").fetchone()[0]); print("Positions:", db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]); print(json.dumps(coverage(root/"captures",at,include_context=True),indent=2))'
```

At pretrial reboot, expect an intact and empty positions table. Preserve the diagnostic result and journal. The process-kill rehearsal already supplies the in-flight duplicate-entry check.

### Actual Slack stale-copy rehearsal

Configure the privately stored incoming webhook at `/etc/swayz/market-evidence.slack-webhook` first. Run before 8 December, ideally by 5 December. The helper pauses only the five-minute copy timer. The collector and watchdog stay active. It installs an automatic 27-minute resume timer before pausing. Later run status after approximately 20 minutes. Confirm the alert arrived in the intended channel and the watchdog journal contains Evidence staleness alert delivered. Restore immediately once confirmed. Check one fresh successful copy and a healthy watchdog run.

```bash
bash /opt/swayz/market-evidence/rehearse_market_evidence_alert.sh start
bash /opt/swayz/market-evidence/rehearse_market_evidence_alert.sh status
bash /opt/swayz/market-evidence/rehearse_market_evidence_alert.sh restore
```
