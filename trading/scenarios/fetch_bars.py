"""Download development price bars for cross-market paper research."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from trading.pretraining import FINAL_TEST_FROM

SERIES = ("SPY", "GLD", "BTC-USD", "ETH-USD", "SLV", "USO", "QQQ")


def restrict(data, start, end):
    # Some vendors append a current quote even with a historical end parameter.
    # Use only in-window indices and keep meta limited to the instrument identity.
    timestamps = data["timestamp"]
    selected = [
        i for i, t in enumerate(timestamps) if start.timestamp() <= t < end.timestamp()
    ]
    if not selected:
        raise ValueError("No in-window bars")
    return {
        "timestamp": [timestamps[i] for i in selected],
        "meta": {
            k: data["meta"].get(k)
            for k in ("symbol", "currency", "exchangeTimezoneName", "dataGranularity")
        },
        "indicators": {
            k: [
                {field: [v[i] for i in selected] for field, v in group.items()}
                for group in groups
            ]
            for k, groups in data["indicators"].items()
        },
    }


def fetch(symbol, start, end, interval="1d"):
    if not start < end or end.date() > FINAL_TEST_FROM:
        raise ValueError(
            "Use a development window ending by the sealed cutoff (exclusive)"
        )
    params = urlencode(
        dict(
            period1=int(start.timestamp()),
            period2=int(end.timestamp()),
            interval=interval,
        )
    )
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?{params}"
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=25) as response:
        reply = json.load(response)["chart"]
    (data,) = reply["result"]
    if data["meta"]["symbol"] != symbol:
        raise ValueError("Symbol mismatch")
    return {"symbol": symbol, "url": url, "data": restrict(data, start, end)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--interval", choices=("1d", "1h"), default="1d")
    parser.add_argument("--symbols", nargs="+", default=SERIES)
    parser.add_argument("--start", default="2016-01-01")
    parser.add_argument("--end", default=FINAL_TEST_FROM.isoformat())
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    start, end = [
        datetime.strptime(x, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        for x in (args.start, args.end)
    ]
    for symbol in args.symbols:
        data = fetch(symbol, start, end, args.interval)
        (args.destination / (quote(symbol, safe="") + ".json")).write_text(
            json.dumps(data)
        )


if __name__ == "__main__":
    main()
