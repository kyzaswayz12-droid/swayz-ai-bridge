# Frozen candle-only hybrid, 2017–2023

Replayed the existing July 2026 tree-plus-neural artifact without refitting. Canonical artifact SHA-256 is `52e0e4ff5bb6468d2c8501ec75fa80d95bf1effbc3331478c76ea7bb3ae13704`. Its tree labels end on 2 April 2026 and neural labels end on 30 June 2026. The comparison uses December 2016 for warm-up, public Coinbase hourly candles, the existing candle-derived features including volume, and the frozen positive-score decision. The benchmark enters on a negative 24-hour return and positive seven-day return. Both policies have a one-hour delay and a 72-hour hold from entry. Each calendar year ends flat for this analysis. Only shared, complete, priceable signal hours enter the comparison. Score every signal, with zero payoff when the policy sits out. This diagnostic allows overlapping positions and excludes costs.

| Year | Hybrid gross bps per signal | Dip gross bps per signal | Hybrid entries | Dip entries |
|---|---:|---:|---:|---:|
| 2017 | +53.10 | +39.56 | 2,360 | 1,612 |
| 2018 | +15.83 | −18.99 | 3,352 | 1,344 |
| 2019 | +32.59 | +3.53 | 3,450 | 1,697 |
| 2020 | +78.84 | +32.42 | 3,082 | 1,694 |
| 2021 | +16.66 | +14.82 | 3,221 | 1,749 |
| 2022 | −14.91 | −18.60 | 3,753 | 1,642 |
| 2023 | +38.16 | +13.45 | 3,499 | 1,906 |
| Pooled | +30.73 | +9.17 | 22,717 | 11,644 |

Across 57,085 signal hours, the paired difference is +21.56 bps per signal. The 90% interval is +7.48 to +35.65 bps, from 5,000 joint 14-day block bootstrap draws stratified by year. Among selected entries, gross means are +77.22 bps for the hybrid and +44.96 bps for the dip rule. These periods supplied no fitting rows for the frozen model and were previously examined for the dip rule. The hybrid entered 1.95 times as often, which changes exposure. Both policies lost gross in 2022. Preserve this result as a diagnostic and use a separate comparison under common exposure, position capacity and costs before any promotion.
