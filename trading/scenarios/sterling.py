"""Compare GBP exposure through EUR/GBP and GBP/USD after timestamped UK CPI."""

import numpy as np
import pandas as pd

from .common import CUTOFF, cost_factor, summary
from .portfolios import vendor_bars


def sterling(directory, releases, cost_bps):
    cost_factor(cost_bps, 0)
    eg = vendor_bars(directory / "EURGBP%3DX.json")
    gu = vendor_bars(directory / "GBPUSD%3DX.json")
    events = []
    for row in pd.read_csv(releases).itertuples(index=False):
        at = pd.Timestamp(row.available_at).tz_convert("UTC")
        hr = pd.Timedelta(hours=1)
        if at + 3 * hr >= CUTOFF:
            raise ValueError("Reserved outcome window")
        prices = []
        for series in (eg, gu):
            prices.append(
                [
                    series[k].get(t, np.nan)
                    for k, t in (
                        ("open", at),
                        ("close", at),
                        ("open", at + 2 * hr),
                        ("open", at + 3 * hr),
                    )
                ]
            )
        rec = {"release": at.isoformat(), "source": row.source_url}
        a, b = np.asarray(prices)
        if not np.isfinite(prices).all():
            rec["coverage"] = "missing"
        elif np.sign(a[1] - a[0]) != -np.sign(b[1] - b[0]) or b[1] == b[0]:
            rec["coverage"] = "sterling_direction_unconfirmed"
        else:
            direction = np.sign(b[1] - b[0])
            rec["coverage"] = "priced"
            # P&L on equal GBP notionals. Translate each leg back at the exit FX rate.
            rec["eur_gbp_net_bps"] = (
                direction * (1 - a[3] / a[2]) * 10000 - 2 * cost_bps
            )
            rec["gbp_usd_net_bps"] = (
                direction * (1 - b[2] / b[3]) * 10000 - 2 * cost_bps
            )
        events.append(rec)
    paired = [r for r in events if r["coverage"] == "priced"]
    return {
        "scenarios": {
            "85": {
                "events": events,
                "cost_bps_per_leg": cost_bps,
                "measurement": "GBP-normalized indicative FX returns, flat spread/fee assumption per side; no executable FX depth",
                "signal": summary([r["eur_gbp_net_bps"] for r in paired]),
                "control": summary([r["gbp_usd_net_bps"] for r in paired]),
                "paired_difference": summary(
                    [r["eur_gbp_net_bps"] - r["gbp_usd_net_bps"] for r in paired]
                ),
            }
        }
    }
