"""Point-in-time candle geometry, chart patterns and displayed-liquidity features."""
from collections import defaultdict
import csv
from dataclasses import dataclass
from math import isfinite, log

from .btc_swing_context_data import FINAL, HOUR, VENUES

SHAPE = ("body_signed_fraction", "upper_wick_fraction", "lower_wick_fraction",
         "range_bps", "close_location")
PATTERNS = ("doji", "hammer_shape", "shooting_star_shape", "bullish_engulfing",
            "bearish_engulfing", "head_shoulders_break", "inverse_head_shoulders_break")
BOOK = tuple(f"{venue}_{name}" for venue in VENUES for name in
             ("spread_bps", "depth_imbalance", "spread_change_bps", "bid_depth_log_change",
              "ask_depth_log_change"))
PIVOT_RADIUS = 3
LOOKBACK = 96
MAX_BOOK_AGE_US = 15_000_000


@dataclass(frozen=True)
class Bar:
    opening: float
    high: float
    low: float
    close: float


def read_bars(paths):
    bars = {}
    for path in paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                at = int(row["bucket_start_seconds"])
                chart = Bar(*(float(row[n]) for n in ("open", "high", "low", "close")))
                if (at >= FINAL or at % HOUR or at in bars
                        or not all(isfinite(v) for v in (chart.opening, chart.high, chart.low, chart.close))
                        or not 0 < chart.low <= min(chart.opening, chart.close)
                        or not max(chart.opening, chart.close) <= chart.high):
                    raise ValueError("Invalid, duplicate or reserved OHLC row")
                bars[at] = chart
    return bars


def shape(bar):
    width = bar.high - bar.low
    if not width:
        return 0.0, 0.0, 0.0, 0.0, 0.5
    return ((bar.close - bar.opening) / width, (bar.high - max(bar.opening, bar.close)) / width,
            (min(bar.opening, bar.close) - bar.low) / width,
            width / bar.opening * 10_000, (bar.close - bar.low) / width)


def confirmed_peaks(values, radius=PIVOT_RADIUS):
    return [i for i in range(radius, len(values) - radius)
            if all(values[i] > values[j] for j in range(i - radius, i + radius + 1) if i != j)]


def neckline_break(bars, inverse=False):
    """Three confirmed pivots, similar shoulders, and a closed-candle neckline cross."""
    sign = -1 if inverse else 1
    peaks = [-b.low if inverse else b.high for b in bars]
    troughs = [-b.high if inverse else b.low for b in bars]
    turns = confirmed_peaks(peaks)
    current = len(bars) - 1
    for left, head, right in reversed(list(zip(turns, turns[1:], turns[2:]))):
        if current - (right + PIVOT_RADIUS) > 24 or min(head - left, right - head) < 4:
            continue
        shoulder_a, crown, shoulder_b = (peaks[i] for i in (left, head, right))
        if crown - max(shoulder_a, shoulder_b) < abs(crown) * 0.01:
            continue
        if abs(shoulder_a - shoulder_b) > abs(crown) * 0.03:
            continue
        one = min(range(left + 1, head), key=troughs.__getitem__)
        two = min(range(head + 1, right), key=troughs.__getitem__)
        if min(shoulder_a, shoulder_b) <= max(troughs[one], troughs[two]):
            continue
        slope = (troughs[two] - troughs[one]) / (two - one)
        previous_line = troughs[two] + slope * (current - 1 - two)
        latest_line = previous_line + slope
        if sign * bars[-2].close >= previous_line and sign * bars[-1].close < latest_line:
            return True
    return False


def candle_features(bars, decision):
    recent = [bars.get(at) for at in range(decision - LOOKBACK * HOUR, decision, HOUR)]
    if any(bar is None for bar in recent):
        return None
    prior, last = recent[-2:]
    geometry = shape(last)
    body, upper, lower, width, _ = geometry
    engulf_up = prior.opening > prior.close and last.close > last.opening and (
        last.opening <= prior.close and last.close >= prior.opening)
    engulf_down = prior.opening < prior.close and last.close < last.opening and (
        last.opening >= prior.close and last.close <= prior.opening)
    pattern = (width > 0 and abs(body) <= 0.10, abs(body) > 0.10 and lower >= 2 * abs(body) and upper <= 0.25,
               abs(body) > 0.10 and upper >= 2 * abs(body) and lower <= 0.25, engulf_up, engulf_down,
               neckline_break(recent), neckline_break(recent, inverse=True))
    return geometry, tuple(map(float, pattern))


def book_snapshot(row):
    bid, ask, bid_size, ask_size = tuple(float(row[k]) for k in ("bid", "ask", "bid_size_btc", "ask_size_btc"))
    if not all(isfinite(value) for value in (bid, ask, bid_size, ask_size)):
        return None
    if not 0 < bid < ask or min(bid_size, ask_size) <= 0:
        return None
    return (10_000 * (ask - bid) / ((ask + bid) / 2), bid_size, ask_size)


def read_book_changes(paths):
    snapshots = defaultdict(dict)
    hour_us = HOUR * 10**6
    minute_us = 60 * 10**6
    for path in paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                at = int(row["available_at_us"])
                hour = (at + hour_us - 1) // hour_us * hour_us
                lag = hour - at
                if lag <= MAX_BOOK_AGE_US:
                    cutoff = hour
                elif minute_us <= lag <= minute_us + MAX_BOOK_AGE_US:
                    cutoff = hour - minute_us
                else:
                    continue
                venue = row["venue"]
                received = int(row["source_received_at_us"])
                if (venue not in VENUES or row["instrument"] != "BTC/USD" or hour >= FINAL * 10**6
                        or received > at or not 0 <= cutoff - received <= MAX_BOOK_AGE_US):
                    continue
                book = book_snapshot(row)
                if book is None:
                    continue
                key = (venue, cutoff == hour)
                prior = snapshots[hour].get(key)
                if prior is None or prior[0] < received:
                    snapshots[hour][key] = (received, *book)
    output = {}
    for hour, views in snapshots.items():
        if len(views) != 2 * len(VENUES):
            continue
        values = []
        for venue in VENUES:
            _, spread, bid, ask = views[venue, True]
            _, old_spread, old_bid, old_ask = views[venue, False]
            values.extend((spread, (bid - ask) / (bid + ask), spread - old_spread,
                           log(bid) - log(old_bid), log(ask) - log(old_ask)))
        output[hour // 10**6] = values
    return output
