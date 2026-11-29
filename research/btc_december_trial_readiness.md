# December BTC/USD paper-readiness protocol

Registered on 29 November 2026, before the first eligible December signal. The starting rule and paper parameters are the manifest from deployed revision `e66f1f92d70131cf9370d7b9ede85ab4d490d013`, with canonical SHA-256 `f6bb0117a0b44813c2d63b72f7a120e5d6196f240d95fb290dc553184debffc0`. Save the exact manifest and source hashes in the evidence store when applying readiness logging. Label the actual recording time. This records the pre-existing armed rule retrospectively.

## Signal and outages

Use only the 169 required completed Coinbase hourly closes. Write a terminal `data_gap` decision for a valid HTTP response with malformed or incomplete closed-candle data and skip the hour. Transport faults may retry within the original ten-minute decision window. Missed signal hours are recorded and never backfilled. The current forming candle has no role. Research reports normally enumerate observed buckets and require executable prices downstream. When the decision-hour bucket itself is absent but all prior closes exist, the live rule can still evaluate at the fixed clock time.

Reopening the SQLite ledger restores open positions. Attempt the original exit from the archive if both books support it. If the original cannot be priced, use the first eligible hourly retry after resumption, including the current hour if it is still inside the archive waiting window. Log the missing original and flag a later fill. Never backfill a hypothetical exit using another timestamp. A reboot rehearsal must separately verify systemd catch-up and clock synchronization on the Droplet.

## Fills, fees and interpretation

Use arrival-time same-venue book-walk VWAP up to ten levels, buying from asks and selling into bids. Require full 0.001 BTC and fresh eligible books from both venues at submission and arrival. Choose Coinbase as the primary P&L reporting venue before opening results. Report Kraken separately as a cross-check. Both share signal timing. Keep 10 bps per side debited in the frozen paper ledger and 26 bps round trip in the historical reference. Neither is a verified account fee tier.

Checked on 29 November 2026. The UK Kraken Pro standard entry tier lists 40 bps maker and 80 bps taker. Coinbase's UK overview lists up to 40 bps maker and 60 bps taker. Coinbase directs users to the signed-in fee page for the actual account rates, which have not been verified. Verify each BTC/USD order-preview fee privately if needed.

- Kraken Pro UK fees: https://www.kraken.com/gb/pro/fees
- Coinbase Advanced UK overview: https://help.coinbase.com/en-gb/coinbase/trading-and-funding/advanced-trade/what-is-advanced-trade
- Coinbase account fees: https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/advanced-trade-fees

A 40 bps gross advantage over random entries leaves about 17 bps per side for fees after assuming 3 bps per side in non-fee friction. This is a comparative budget. The separate 2019–2022 absolute fixed-BTC replay had a 24 bps all-in break-even per side, equivalent to approximately 21 bps fees with that same friction assumption. The later equal-exposure study's unscaled dip schedule estimated 28.39 bps all-in per side for 2017–2023.

Treat December as an execution and coverage check. The rough 2.75 per month rate implies about two opportunities and around a 12% zero-event probability under a constant-rate Poisson approximation. Clustering and operational exclusions can change both. Draw cost evidence from the book grid. Require at least one full calendar week including weekend samples before reconsidering the historical 26 bps assumption, and preserve the reference for the registered trial.

Report locked or crossed sampled minute books and repeated top-ten depth across three consecutive fresh minute probes. Flag repeated depth with intervening trade prints separately. Genuine stable books can trigger that flag. Existing fill eligibility rejects locked/crossed endpoint books. Preserve daily SHA-256 manifests of finalized pairs by UTC start date. Do not change the collector, paper position size or risk settings for these checks.

## Predeployment verification

The archived 2023 parity replay compared the live function against the research regime and dip predicates. All 8,588 comparable hours agreed, including 1,908 signals and 6,680 sit-outs. There were 171 rejected closed-candle lookbacks. One hour had a complete closed lookback and no archived decision-hour bucket. It was eligible for a live evaluation and absent from research enumeration. A deliberately extreme forming candle did not alter the results. Deleting an additional closed candle caused 169 additional lookback rejections.

An isolated SQLite rehearsal closed the connection after both entries, reopened the ledger three hours after the scheduled exit, and exercised the first available hourly retry with mocked book inputs. Both positions settled as late exits and the records contained no duplicate entry. The test also exercised the no-entry rule on a malformed or incomplete closed-candle response. Droplet time sync and timer persistence are printed by the installer. Actual reboot behavior remains to be observed on Droplet 2.
