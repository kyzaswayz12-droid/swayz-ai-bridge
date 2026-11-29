"""Build decision-time context without backfilling stale or unpublished observations."""
from bisect import bisect_right
from datetime import datetime
import csv
from collections import defaultdict
from math import log1p

HOUR = 3600
FINAL = int(datetime.fromisoformat("2026-09-01T00:00:00+00:00").timestamp())
VENUES = ("coinbase", "kraken")


def read_hourly_liquidity(paths, features=()):
    quotes = defaultdict(dict)
    volumes = defaultdict(dict)
    for path in paths:
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                venue = row["venue"]
                at = int(row["available_at_us"])
                cutoff = ((at + 10**6 * HOUR - 1) // (10**6 * HOUR)) * (10**6 * HOUR)
                if venue not in VENUES or cutoff >= FINAL * 10**6 or cutoff - at > 15 * 10**6:
                    continue
                received = int(row["source_received_at_us"])
                if not 0 <= cutoff - received <= 15 * 10**6 or received > at:
                    continue
                bid, ask, bid_size, ask_size = (float(row[k]) for k in ("bid","ask","bid_size_btc","ask_size_btc"))
                if not 0 < bid < ask or min(bid_size, ask_size) <= 0:
                    continue
                stamp = cutoff // 10**6
                mid = (ask + bid) / 2
                item = (received, (ask - bid) / mid * 10000, min(bid_size, ask_size), mid)
                previous = quotes[stamp].get(venue)
                if previous is None or received > previous[0]:
                    quotes[stamp][venue] = item
    for path in features:
        with path.open(newline="", encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                venue = row["venue"]
                at = int(datetime.fromisoformat(row["available_at_utc"]).timestamp())
                if at >= FINAL or at % HOUR or venue not in VENUES:
                    continue
                if not row["traded_btc_last_minute"]:
                    continue
                volumes[at][venue] = float(row["traded_btc_last_minute"])
    output = {}
    for at, by_venue in quotes.items():
        if not all(v in by_venue for v in VENUES):
            continue
        c, k = (by_venue[v] for v in VENUES)
        peer_gap = (c[3] - k[3]) / k[3] * 10000
        traded = volumes[at]
        output[at] = (c[1], k[1], log1p(c[2]), log1p(k[2]), peer_gap,
                      log1p(traded.get("coinbase",0)), log1p(traded.get("kraken",0)),
                      float("coinbase" in traded), float("kraken" in traded))
    return output


def macro_features(at, events):
    cpi, fed = (events[kind] for kind in ("cpi", "fomc"))
    cpi_times, cpi_rows = cpi
    fed_times, _ = fed
    i, j = bisect_right(cpi_times, at)-1, bisect_right(fed_times, at)-1
    if min(i,j)<0:
        return None
    age_cpi, age_fed = ((at - t) / HOUR for t in (cpi_times[i],fed_times[j]))
    return (float(cpi_rows[i]["actual"]), log1p(age_cpi), log1p(age_fed),
            float(age_cpi<=24), float(age_fed<=24))


def macro_timeline(rows):
    timeline = {}
    for kind in ("cpi","fomc"):
        by_at = {int(datetime.fromisoformat(row["available_at_utc"]).timestamp()):row
                 for row in rows if row["kind"]==kind}
        at = sorted(by_at)
        if at and at[-1] >= FINAL:
            raise ValueError("Final-test event is reserved")
        timeline[kind] = (at, [by_at[t] for t in at])
    return timeline


def derivatives_features(at, funding_times, funding, premium):
    # Exact boundary prints and archives known only to the second can arrive after the decision.
    i = bisect_right(funding_times,at-1)-1
    point = at-HOUR
    if i < 0 or at-funding_times[i] > 12*HOUR or point not in premium:
        return None
    return (funding[funding_times[i]], premium[point], log1p((at-funding_times[i])/HOUR))
