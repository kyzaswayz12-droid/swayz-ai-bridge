"""Prepare and audit chronological BTC/USD features without fitting a model."""
import argparse
from collections import Counter, defaultdict, deque
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
import json
from math import isfinite, sqrt
from pathlib import Path
from zoneinfo import ZoneInfo

from .quote_coverage import NAME
from .market_context import ContextTimeline


D = Decimal
MINUTE_US = 60_000_000
VALIDATION_FROM = date(2026, 7, 1)
FINAL_TEST_FROM = date(2026, 9, 1)
LOCAL_HOURS = {
    "london": ZoneInfo("Europe/London"), "new_york": ZoneInfo("America/New_York"),
    "tokyo": ZoneInfo("Asia/Tokyo"),
}


def data_split(utc_date):
    if utc_date < VALIDATION_FROM:
        return "fit"
    return "validation" if utc_date < FINAL_TEST_FROM else "final_test"


def trade_minutes(paths):
    volumes = {}
    covered = set()
    for path in paths:
        match = NAME.fullmatch(path.name)
        if not match:
            raise ValueError(f"Unexpected trade filename: {path.name}")
        venue, day_text = match.groups()
        day = date.fromisoformat(day_text)
        if data_split(day) == "final_test":
            continue
        covered.add((venue, day))
        with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                received = int(row["local_timestamp"])
                minute = received // MINUTE_US
                if datetime.fromtimestamp(minute * 60, timezone.utc).date() != day:
                    continue
                if row["exchange"] != venue or row["symbol"].upper().replace("-", "/") not in ("BTC/USD", "XBT/USD"):
                    raise ValueError(f"Unexpected trade venue or instrument: {path.name}")
                amount = D(row["amount"])
                if not amount.is_finite() or amount <= 0:
                    raise ValueError(f"Invalid trade amount: {path.name}")
                key = venue, minute
                volumes[key] = volumes.get(key, D(0)) + amount
    return volumes, covered


def quote_minutes(paths):
    """Read development data into minute closes. Final-test rows are skipped."""
    minutes = {}
    for path in paths:
        with path.open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                if row["split"] == "held_out":
                    continue
                bucket = int(row["bucket_start_us"])
                available = int(row["available_at_us"])
                minute = bucket // MINUTE_US
                if bucket % MINUTE_US < 55_000_000 or available > (minute + 1) * MINUTE_US:
                    continue
                limits = datetime.fromtimestamp(minute * 60, timezone.utc)
                if data_split(limits.date()) == "final_test":
                    continue
                key = row["venue"], minute
                previous = minutes.get(key)
                if previous is None or available >= previous[0]:
                    bid, ask = float(row["bid"]), float(row["ask"])
                    minutes[key] = available, (bid + ask) / 2, (ask - bid) / ((bid + ask) / 2) * 10000
    return minutes


def development_features(minutes, volumes, coverage, context=None):
    history = deque(maxlen=16)
    last_venue = None
    for (venue, minute), (_, midpoint, spread) in sorted(minutes.items()):
        if venue != last_venue or (history and history[-1][0] != minute - 1):
            history.clear()
        last_venue = venue
        history.append((minute, midpoint))
        if len(history) < 16:
            continue
        change = (midpoint / history[0][1] - 1) * 10000
        observations = [price for _, price in history]
        volatility = sqrt(sum(((b / a - 1) * 10000) ** 2 for a, b in zip(observations, observations[1:])))
        end = datetime.fromtimestamp((minute + 1) * 60, timezone.utc)
        utc_date = datetime.fromtimestamp(minute * 60, timezone.utc).date()
        if data_split(end.date()) == "final_test":
            continue
        local_clocks = {name: end.astimezone(zone) for name, zone in LOCAL_HOURS.items()}
        cpi = context.latest(end, "cpi") if context is not None else None
        news = context.latest(end, "policy_news") if context is not None else None
        yield {
            "venue": venue, "available_at_utc": end.isoformat(), "split": data_split(end.date()),
            "midpoint": midpoint, "spread_bps": spread,
            "traded_btc_last_minute": volumes.get((venue, minute), D(0)) if (venue, utc_date) in coverage else None,
            "direction": "rising" if change >= 15 else "falling" if change <= -15 else "sideways",
            "return_15m_bps": change, "realized_volatility_15m_bps": volatility,
            "volatility": "calm" if volatility < 8 else "volatile" if volatility >= 25 else "moderate",
            "utc_day_type": "weekend" if end.weekday() >= 5 else "weekday",
            **{f"{name}_local_time": clock.isoformat() for name, clock in local_clocks.items()},
            "regional_hour_overlap": "+".join(name for name, clock in local_clocks.items()
                                              if 8 <= clock.hour < 17) or "outside_defined_hours",
            "cpi_actual_monthly_percent": cpi.get("actual_monthly_percent") if cpi else None,
            "cpi_surprise_percentage_points": cpi.get("surprise_percentage_points") if cpi else None,
            "cpi_available_at_utc": cpi["available_at_utc"] if cpi else None,
            "policy_news_available_at_utc": news["available_at_utc"] if news else None,
            "policy_news_source": news["source_url"] if news else None,
        }


def calibration_report(fit_labels, observations):
    """Compare binary scores with a fit-only base rate and always-defer."""
    fit = list(fit_labels)
    cases = list(observations)
    if not fit or not cases:
        raise ValueError("Calibration needs fit labels and later observations")
    base_rate = sum(fit) / len(fit)
    bands = defaultdict(list)
    for score, outcome in cases:
        if not isfinite(score) or not 0 <= score <= 1:
            raise ValueError("Score must be finite and in [0, 1]")
        bands[min(int(score * 10), 9)].append((score, outcome))
    loss = lambda scores: sum((score - int(actual)) ** 2 for score, actual in scores) / len(cases)
    decisions = [(score, outcome) for score, outcome in cases if max(score, 1 - score) >= 0.8]
    return {
        "count": len(cases), "brier_score": loss(cases),
        "fit_rate_brier_score": loss([(base_rate, actual) for _, actual in cases]),
        "always_defer_coverage": 0,
        "model_coverage": len(decisions) / len(cases),
        "confident_false_accepts": sum(score >= 0.8 and not actual for score, actual in decisions),
        "probability_buckets": [
            {"from": index / 10, "observations": len(rows),
             "mean_score": sum(score for score, _ in rows) / len(rows),
             "observed_accept_rate": sum(actual for _, actual in rows) / len(rows)}
            for index, rows in sorted(bands.items())
        ],
    }


def grouped_calibration(fit_labels, predictions):
    """Report calibration and baselines globally and by market condition."""
    fit = list(fit_labels)
    groups = defaultdict(list)
    for row in predictions:
        result = row["score"], row["accepted"]
        groups["overall"].append(result)
        for feature in ("venue", "direction", "volatility", "utc_day_type", "regional_hour_overlap"):
            groups[f"{feature}={row[feature]}"].append(result)
    return {group: calibration_report(fit, rows) for group, rows in sorted(groups.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quotes", type=Path, nargs="+", required=True)
    parser.add_argument("--trades", type=Path, required=True, help="Directory of named trade archives")
    parser.add_argument("--output", type=Path, required=True, help="New CSV file")
    parser.add_argument("--context", type=Path, help="JSON market releases with explicit availability timestamps")
    args = parser.parse_args()
    volumes, coverage = trade_minutes(sorted(args.trades.glob("*.csv.gz")))
    context = ContextTimeline(json.loads(args.context.read_text(encoding="utf-8"))) if args.context else None
    rows = list(development_features(quote_minutes(args.quotes), volumes, coverage, context))
    if not rows:
        parser.error("No development windows have 15 consecutive minutes of history")
    with args.output.open("x", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    dimensions = ("venue", "direction", "volatility", "utc_day_type", "regional_hour_overlap")
    summary = {key: dict(Counter(row[key] for row in rows)) for key in ("split", *dimensions)}
    summary["by_split"] = {}
    for split in summary["split"]:
        subset = [row for row in rows if row["split"] == split]
        summary["by_split"][split] = {
            **{key: dict(Counter(row[key] for row in subset)) for key in dimensions},
            "local_hour": {name: dict(sorted(Counter(row[f"{name}_local_time"][11:13]
                                                      for row in subset).items())) for name in LOCAL_HOURS},
            "spread_bps": {
                "below_1": sum(row["spread_bps"] < 1 for row in subset),
                "1_to_5": sum(1 <= row["spread_bps"] <= 5 for row in subset),
                "above_5": sum(row["spread_bps"] > 5 for row in subset),
            },
            "trade_volume_rows": sum(row["traded_btc_last_minute"] is not None for row in subset),
            "cpi_surprise_rows": sum(row["cpi_surprise_percentage_points"] is not None for row in subset),
        }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
