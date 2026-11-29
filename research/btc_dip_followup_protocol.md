# Frozen BTC/USD dip-rule follow-up

This protocol is committed before computing any 2023 horizon beyond the already reported 72-hour result. The 2023 fixed 72-hour result is known; the shape of its seven-horizon curve is the prospective research hypothesis.

## 2023 horizon-curve test

Freeze the seven-day uptrend plus 24-hour dip rule, the one-hour entry delay, and the horizons 6, 12, 24, 48, 72, 120 and 168 hours. Use the same eligible 2023 entries at every horizon and December 2022 only for warm-up. Use UTC calendar quarters with complete common endpoint coverage. Relax the position limit for the signal-level curve and preserve one position at a time for the separate portfolio replay. Use the existing 14-day time blocks, the past-volatility and weekday matching, the 2,000 joint clustered placebo draws, and the 5,000 time-block bootstrap draws. Keep the seven-horizon maximum adjustment.

Hypothesis: gross excess over matched placebos rises approximately linearly in hours. Fit ordinary least squares with an intercept across the seven equally weighted horizon points. Call the curve consistent with this hypothesis only if the estimated slope is positive, the central 90% time-block bootstrap interval for the slope is entirely above zero, and the observed linear fit has R-squared at least 0.80. Report all seven points even if the hypothesis fails. This is a fixed retrospective test of previously uncomputed horizons, not selection of a new production rule. Treat 2023 as used after the test.

## Exposure benchmark

For each horizon and quarter, run the original one-position schedule and compare against holding a fraction of 0.001 BTC continuously across the same interval. Set the fraction equal to the proportion of hours spent in the strategy's open positions. Use frictionless benchmark pricing to isolate passive exposure. Compare after-cost strategy dollars and matched-exposure benchmark dollars, and report the difference. Realised capital-time exposure is used as a diagnostic matched benchmark, not a decision-time tradable rule or a fitted regression beta. Report 2023 and the prior development windows separately.

## 2019 to 2022 regime check

Use Coinbase BTC/USD hourly candles. December 2018 is warm-up. Evaluate only the frozen 72-hour rule and the prior one-position placebo procedure in UTC quarterly windows. Report the four years separately and combined. No threshold selection or horizon sweep on these years. Record coverage gaps and retain the previously sealed September to November 2026 interval.

## Wait-policy sensitivity

Use the same eligible dip entry signals as the immediate-buy control. Compare an immediate paper market order with two fixed 24-hour waiting policies, one which skips at timeout and one which falls back to a paper market order. Set the resting buy limit half of the prior 24-hour realised volatility below the last completed candle close. A resting candle-based fill requires price to go at least five basis points below the limit. Record the fill as observed when that hour closes. Apply the same base fees initially and give no passive fee credit. Orders/waiting reserve the single-position slot until filled and closed or timed out. Hold for 72 hours from known entry. Report isolated expected net per signal including skips, feasible portfolio results, and post-fill drift from the entry price to the hourly open one and six hours later. Historical candle executions are hypothetical and cannot establish queue fills. Use only the development windows through August 2026.
