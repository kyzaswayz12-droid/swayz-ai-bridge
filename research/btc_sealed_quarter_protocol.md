# Frozen 72-hour dip rule, sealed September–November 2026 replay

Registered on 29 November 2026 before using the sealed evaluation prices. Open the Coinbase BTC/USD evaluation interval from 1 September 00:00 UTC through 1 December 00:00 UTC, end exclusive, once the full period is available. Use completed August candles only for trailing signals. Preserve the raw slice, SHA-256, code revision, every decision and result.

Use the frozen seven-day uptrend and 24-hour dip, a one-hour lag, a 72-hour hold from entry and one position at a time. Start flat. Only new decisions with entry and exit hourly opens inside the quarter qualify. Use the same reference-schedule eligibility, price checks and UTC boundaries as the 2019–2023 replay. Price both legs at the hourly open with 10 bps fees and 3 bps adverse slippage per side. Report missing hours, eligible and scheduled signals, pricing exclusions, paired matched placebo excess and its 90% interval, fixed-size USD P&L, and mean after-cost bps per fully priced trade. Use the same matching and resampling implementation as the frozen 72-hour older-data audit. These results do not change the fixed benchmark.

The primary result passes the historical-range check when the mean after-cost return is at least the lowest of the 20 calendar-quarter means from the 2019–2023 72-hour replays. Use the historical floor at full precision: minus 208.50109171937095 bps per trade. The observed historical range extended to plus 319.47300639923554 bps. The upper endpoint is descriptive. An after-cost loss can pass. Report a result as inconclusive with fewer than five priced round trips or when a selected trade cannot be priced. The calendar window stays fixed. Reaching five trades permits the range check and still leaves high sampling uncertainty. Report the matched-random gross advantage and interval as descriptive results. The small quarterly sample gives an imprecise estimate, so these results carry no decision threshold.

Treat the historical floor as a tripwire. Passing validates neither profitability, entry skill, execution quality, nor readiness for live use. If it trips, audit the data, replay and costs first. If the result is valid, keep the rule at benchmark-only status and suspend any promotion work pending a documented review. Preserve the first result and fixed quarter in either case.

Record the first valid sealed result permanently. Do not adjust the rule, cost assumption, or reporting criterion with those observations. Keep the barrier, waiting branch and learned swing model out of this evaluation.

## December paper execution audit

Use the existing 0.001 BTC per venue trial and its entry and exit book snapshots. Measure the signed difference between the simulated fill VWAP and the venue midpoint at submission. Decompose the price component into the midpoint move up to arrival and the spread and depth paid at arrival. Show fees separately and compare all-in cost to 13 bps per side and 26 bps for a completed round trip. Report each observation and the median and range by venue and side. Include cancellations, missing-book attempts, unfilled or late exits, and the count of distinct signal timestamps so concurrent signals are visible. Keep the denominator for the December cost estimates visible. Paper fills and a small sample measure observed conditions in the captured books.

No changes to the live services or trial ledger are needed. Review the December ledger after outstanding 72-hour exits have resolved. Keep the learned swing model paused until a frozen candidate beats the dip rule on gross signal-level outcomes on a separately designated, purged out-of-sample comparison.

## Broader paper execution sampling and passive probes

Sample every five minutes on a fixed UTC grid. For both sides and both venues, sweep up to ten arrival book levels for 0.001 BTC using the same timestamp offsets and book eligibility as the forward trial. Report price cost, assumed fees and all-in cost distributions per venue and side, along with coverage. The grid estimates small-order costs. Concurrent sides and venues, and nearby timestamps, can share market conditions. Use the actual dip-trial paper attempts to check agreement with the reconstruction at their exact timestamps.

Use the already captured trade prints for the passive study. Reconstruct the frozen wait-policy bid from the completed Coinbase candles and observe each venue for 24 hours. Record the first print at or below the bid and the first print at least 5 bps through it. Require verified continuous archive coverage for the wait window. Measure 1h and 6h midpoint drift from the trade-through timestamp relative to the limit, using fresh books. Counts describe price touches and trade-throughs. Queue priority and hypothetical fills remain unobserved. Keep this research outside the existing forward trial.

From an extracted checkout of the study revision on Droplet 2, run the following read-only command for a UTC interval with retained captures.

```bash
python3 -B -m trading.btc_book_execution_study /var/lib/swayz-market-capture --start 2026-12-01T00:00:00Z --end 2026-12-02T00:00:00Z --ledger /var/lib/swayz-forward-dip/trial.sqlite3
```

For the passive replay, add `--candles` and a December Coinbase hourly CSV with `bucket_start_seconds` and `close` columns. Include the December warm-up and select an end time after the last signal's full 24-hour wait and 6-hour drift window. The collector stores both streams in a 512 MiB rolling archive. Retain the finalized book and trade segments together for any window that should remain reproducible after eviction.
