"""Fetch public market quotes and economic observations for offline research."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .market_replay import finite_decimal, timestamp


KRAKEN_SPREAD = "https://api.kraken.com/0/public/Spread"
COINBASE_PRODUCTS = "https://api.exchange.coinbase.com/products/"
BLS_SERIES = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
MAX_RESPONSE_BYTES = 2_000_000
MAX_QUOTE_AGE = timedelta(seconds=15)
MAX_QUOTE_SKEW = timedelta(seconds=5)
MAX_FUTURE_OFFSET = timedelta(seconds=1)


def fetch_json(url, *, expected_type=dict, parse_float=float):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "SwayzMarketResearch/1"})
    with urlopen(request, timeout=15) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Market source response exceeded the size limit")
    payload = json.loads(body, parse_float=parse_float)
    if not isinstance(payload, expected_type):
        raise ValueError("Unexpected market source response format")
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


def coinbase_product_url(product):
    if not re.fullmatch(r"[A-Z0-9]{2,12}-[A-Z0-9]{2,12}", product):
        raise ValueError("Expected a Coinbase product ID, such as BTC-USD")
    return COINBASE_PRODUCTS + product


def coinbase_minute_closes(product, start, end):
    minute = timedelta(minutes=1)
    duration = end - start
    if (not timedelta(0) < duration <= 300 * minute
            or any(at.utcoffset() != timedelta(0) or at.second or at.microsecond for at in (start, end))):
        raise ValueError("Coinbase candles require UTC minute boundaries and a range of at most 300 minutes")
    url = coinbase_product_url(product) + "/candles?" + urlencode({
        "start": start.isoformat(), "end": end.isoformat(), "granularity": 60,
    })
    rows = fetch_json(url, expected_type=list, parse_float=Decimal)
    closes = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 6 or type(row[0]) is not int or row[0] % 60:
            raise ValueError("Unexpected Coinbase minute candle")
        opened = datetime.fromtimestamp(row[0], timezone.utc)
        if not start <= opened < end:
            continue
        close = row[4]
        if not isinstance(close, (int, Decimal)) or isinstance(close, bool):
            raise ValueError("Invalid Coinbase closing price")
        price = Decimal(close)
        if not price.is_finite() or price <= 0 or opened + minute in closes:
            raise ValueError("Invalid or duplicate Coinbase closing price")
        # Coinbase timestamps bucket starts. A close describes the full minute.
        closes[opened + minute] = price
    return closes


def coinbase_book(product):
    payload = fetch_json(coinbase_product_url(product) + "/book?level=1")
    if payload.get("auction_mode", False) is not False:
        raise ValueError("Coinbase book is in auction mode")
    prices = []
    for side in ("bids", "asks"):
        levels = payload.get(side)
        if (not isinstance(levels, list) or len(levels) != 1 or not isinstance(levels[0], list)
                or len(levels[0]) != 3 or not isinstance(levels[0][0], str)):
            raise ValueError(f"Coinbase returned no usable best {side[:-1]}")
        prices.append(finite_decimal(levels[0][0]))
    bid, ask = prices
    if bid <= 0 or ask < bid or not isinstance(payload.get("time"), str):
        raise ValueError("Invalid Coinbase quote or timestamp")
    return {
        "source": "Coinbase Exchange", "product": product, "bid": str(bid), "ask": str(ask),
        "timestamp": timestamp(payload["time"]).isoformat(),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def compare_btc_usd():
    with ThreadPoolExecutor(max_workers=2) as pool:
        kraken_request = pool.submit(kraken_spreads, "XBTUSD")
        coinbase_request = pool.submit(coinbase_book, "BTC-USD")
        kraken = kraken_request.result()
        coinbase = coinbase_request.result()
    now = datetime.now(timezone.utc)
    quotes = [
        {"source": kraken["source"], "product": kraken["venue_pair"],
         "retrieved_at_utc": kraken["retrieved_at_utc"], **kraken["quotes"][-1]},
        coinbase,
    ]
    times = [timestamp(quote["timestamp"]) for quote in quotes]
    issues = []
    for quote, at in zip(quotes, times):
        age = now - at
        quote["age_seconds"] = age.total_seconds()
        if age > MAX_QUOTE_AGE:
            issues.append(f'{quote["source"]} quote is stale')
        elif age < -MAX_FUTURE_OFFSET:
            issues.append(f'{quote["source"]} quote is dated in the future')
    skew = abs(times[0] - times[1])
    if skew > MAX_QUOTE_SKEW:
        issues.append("Venue quote timestamps are too far apart")
    midpoint_gap_bps = None
    if not issues:
        kraken_mid, coinbase_mid = (
            (Decimal(quote["bid"]) + Decimal(quote["ask"])) / 2 for quote in quotes
        )
        midpoint_gap_bps = str((coinbase_mid - kraken_mid) / kraken_mid * 10000)
    return {
        "pair": "BTC/USD", "compared_at_utc": now.isoformat(), "quotes": quotes,
        "quote_skew_seconds": skew.total_seconds(), "comparable": not issues, "issues": issues,
        "coinbase_vs_kraken_midpoint_bps": midpoint_gap_bps,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_subparsers(dest="source", required=True)
    kraken = sources.add_parser("kraken", help="Recent Kraken Spot bid/ask quotes")
    kraken.add_argument("pair")
    kraken.add_argument("--replay-date", type=date.fromisoformat,
                        help="Write only this UTC date as a replay-ready quote CSV")
    bls = sources.add_parser("bls", help="BLS economic series for research")
    bls.add_argument("series_id")
    coinbase = sources.add_parser("coinbase", help="Coinbase Exchange top-of-book snapshot")
    coinbase.add_argument("product")
    sources.add_parser("compare-btc-usd", help="Check freshness and compare BTC/USD quotes across venues")
    args = parser.parse_args()
    try:
        if args.source == "bls":
            result = bls_observations(args.series_id)
        elif args.source == "coinbase":
            result = coinbase_book(args.product)
        elif args.source == "compare-btc-usd":
            result = compare_btc_usd()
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
