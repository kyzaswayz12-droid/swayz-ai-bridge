# December fee sensitivity and recovery checks

Registered on 29 November 2026. December is a paper execution and coverage check. The frozen 26 bps reference is unchanged. Keep realized paper ledger P&L with its original book-walk fills and frozen 10 bps fee debit. Separately score the same observed submission-midpoint entry and exit prices under (1) 10 bps fees and 3 bps non-fee friction per side, giving the 26 bps reference, and (2) venue-specific public UK entry taker fees of 50 bps Coinbase and 80 bps Kraken plus the same 3 bps per side. This sensitivity uses midpoint prices so simulated book-walk costs are not counted twice. Public venue rates are scenarios. Use the account's exact BTC/USD fee only when verified.

Entry is scheduled 3,600 seconds after the decision, with existing submission and arrival offsets. Compare that lag for every scored trip. Score a late exit at its actual eligible retry slot. Keep its lag and P&L separate from on-time trades. A late fill does not substitute a price for the scheduled 72-hour exit. Report unpriceable trips in the denominator for ledger counts. There is no trading or experimental change in this report.

## Historical comparison on identical priced trades

2019–2022, 272 trades, 0.001 BTC fixed size. These are absolute returns rather than the matched-random figure. The fixed-BTC break-even fee with 3 bps per side of other costs is **21.00 bps per side**. The approximately 17 bps reference fee budget comes from the original development matched-coverage sample's +40.08 bps mean gross per priced trade, with 3 bps per side of other costs. Its +24.75 bps gross difference versus matched random entries is a separate statistic.

| Fee scenario | Fee per side | Modeled round-trip friction | Mean net bps per trade | Fixed-size net USD |
|---|---:|---:|---:|---:|
| Frozen reference | 10 bps | 26 bps | +39.14 | +14.41 |
| Coinbase UK entry taker | 50 bps | 106 bps | −40.85 | −37.98 |
| Kraken UK standard entry taker | 80 bps | 166 bps | −100.43 | −77.27 |
| Coinbase UK entry maker with full fills | 25 bps | 56 bps | +9.07 | −5.23 |
| Kraken UK standard entry maker with full fills | 40 bps | 86 bps | −20.91 | −24.88 |

Maker rows are price-and-fee sensitivities assuming identical full fills. They include no queue model or adverse selection. The Coinbase maker row has positive equal-weight bps and negative fixed-BTC dollars, which price-weights later trades. The earlier 60 bps Coinbase sensitivity gives −60.75 mean bps and −$51.07. Coinbase's September 2026 UK announcement gives 50 bps taker and 25 bps maker, superseding the rate used in that earlier comparison. Account-level rates remain unverified.

## Volume

At 0.001 BTC, three round trips per venue and an illustrative $60,000 BTC price, turnover is about $360 over 30 days per venue. Coinbase Advanced's published spot thresholds from Intro through VIP 8 are $0, $10K, $50K, $250K, $1M, $5M, $20M, $50M, $100M, $200M, $500M and $1B. It also lists qualifying derivatives volume or eligible USDC balance alternatives. Mid-tier UK rates need the signed-in fee page.

Kraken Pro's standard UK spot-only thresholds are $0, $2.5K, $10K, $25K, $50K, $100K, $250K, $500K, $1M, $2.5M, $5M, $10M, $50M, $100M, $250M, $400M and $500M. The first maker tier below 17 bps starts at $50K (15 bps). The first taker tier below 17 bps starts at $2.5M (15 bps). Kraken lists derivative-volume and asset-balance alternatives separately.

- Coinbase September announcement and volume chart: https://www.coinbase.com/blog/were-lowering-fees-for-many-active-traders-on-coinbase-advanced
- Coinbase account fee page guidance: https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/advanced-trade-fees
- Kraken Pro UK rates: https://www.kraken.com/gb/pro/fees

## Recovery

The isolated process-kill rehearsal starts the real paper tick, terminates it with SIGKILL immediately after the first position insert and before commit, reopens SQLite and checks integrity. It then reruns the same signal twice. Expected outcome is one decision, one pending entry per venue, a 3,600-second lag, journal mode delete and synchronous 2 (FULL). The installer repeats it on Droplet 2 using a temporary ledger.

A nonempty service start and exit timestamp at or after the latest timer trigger is required to count it as executed. Also inspect the evidence journal for a scheduled period with positive copied_pairs and zero evicted_before_copy. See the run timestamps and copy counts printed by the installer.

The operator rehearsal window is 3 December at 12:00 UTC, with a reminder scheduled and console access required. Reboot only from the Droplet console or a connection you can restore. After reconnecting, check NTP, collector service, persistent timers, service start and exit timestamps, evidence copy counts, and the archived gap around boot. Before the first December signal the live ledger is expected to have zero positions. The synthetic and crash rehearsals provide the in-flight position and duplicate-entry checks.

To verify Slack before 5 December, configure the existing watchdog webhook privately on Droplet 2. With approval for the chosen channel, send a test using a separate temporary watchdog state directory. This tests the real webhook without touching production heartbeats or stopping collection.

```bash
cd /opt/swayz/market-evidence && check=$(mktemp -d /tmp/swayz-watchdog-test.XXXXXX) && python3 -B -m trading.market_evidence_watchdog "$check" /etc/swayz/market-evidence.slack-webhook
```

Expected output is Evidence staleness alert delivered and one message in the destination channel. The message will describe a missing heartbeat because the temporary test directory starts empty.
