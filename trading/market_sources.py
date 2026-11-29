"""Fetch public market quotes and economic observations for offline research."""
import argparse
import csv
from datetime import date, datetime, timezone
import json
import re
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .market_replay import finite_decimal


KRAKEN_SPREAD = "https://api.kraken.com/0/public/Spread"
BLS_SERIES = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
MAX_RESPONSE_BYTES = 2_000_000


def fetch_json(url):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "SwayzMarketResearch/1"})
    with urlopen(request, timeout=15) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Market source response exceeded the size limit")
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("Expected an object from the market source")
    return payload


def kraken_spreads(pair):
    if not re.fullmatch(r"[A-Z0-9]{3,12}(/[A-Z0-9]{2,12})?", pair):
        raise ValueError("Expected an uppercase Kraken pair, such as XBTUSD or BTC/USD")
    payload = fetch_json(KRAKEN_SPREAD + "?" + urlencode({"pair": pair}))
    if payload.get("error") != [] or not isinstance(payload.get("result"), dict):
        raise ValueError("Kraken did not return spreads successfully")
    book = {key: value for key, value in payload["result"].items() if key != "last"}
    if len(book) != 1:
        raise ValueError("Expected spreads for exactly one Kraken pair")
    venue_pair, rows = next(iter(book.items()))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Kraken returned no spread data")
    quotes = []
    previous = None
    for row in rows:
        if (not isinstance(row, list) or len(row) != 3 or type(row[0]) is not int
                or not all(isinstance(value, str) for value in row[1:])):
            raise ValueError("Unexpected Kraken spread row")
        timestamp, raw_bid, raw_ask = row
        bid, ask = finite_decimal(raw_bid), finite_decimal(raw_ask)
        if bid <= 0 or ask < bid or (previous is not None and timestamp < previous):
            raise ValueError("Invalid or out-of-order Kraken quote")
        quotes.append({"timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                       "bid": raw_bid, "ask": raw_ask})
        previous = timestamp
    return {"source": "Kraken Spot", "requested_pair": pair, "venue_pair": venue_pair,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(), "quotes": quotes}


def bls_observations(series_id):
    if not re.fullmatch(r"[A-Z0-9-]{5,40}", series_id):
        raise ValueError("Expected a BLS series ID")
    payload = fetch_json(BLS_SERIES + series_id)
    if payload.get("status") != "REQUEST_SUCCEEDED" or not isinstance(payload.get("Results"), dict):
        raise ValueError("BLS did not return observations successfully")
    series = payload["Results"].get("series")
    if (not isinstance(series, list) or len(series) != 1 or not isinstance(series[0], dict)
            or series[0].get("seriesID") != series_id
            or not isinstance(series[0].get("data"), list) or not series[0]["data"]):
        raise ValueError("BLS did not return data for the requested series")
    # Observation periods identify what the statistics cover. The endpoint does
    # not establish when those exact values were first available to market users.
    return {"source": "U.S. Bureau of Labor Statistics", "series_id": series_id,
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
            "point_in_time_replay_eligible": False, "observations": series[0]["data"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_subparsers(dest="source", required=True)
    kraken = sources.add_parser("kraken", help="Recent Kraken Spot bid/ask quotes")
    kraken.add_argument("pair")
    kraken.add_argument("--replay-date", type=date.fromisoformat,
                        help="Write only this UTC date as a replay-ready quote CSV")
    bls = sources.add_parser("bls", help="BLS economic series for research")
    bls.add_argument("series_id")
    args = parser.parse_args()
    try:
        if args.source == "bls":
            result = bls_observations(args.series_id)
        else:
            result = kraken_spreads(args.pair)
            if args.replay_date is not None:
                day = args.replay_date.isoformat()
                quotes = [row for row in result["quotes"] if row["timestamp"][:10] == day]
                if not quotes:
                    raise ValueError(f"Kraken's recent quote window has no data for {day}")
                writer = csv.DictWriter(sys.stdout, fieldnames=("timestamp", "bid", "ask"), lineterminator="\n")
                writer.writeheader()
                writer.writerows(quotes)
                return
    except (OSError, ValueError, OverflowError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
