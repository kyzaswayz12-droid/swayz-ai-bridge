"""Fetch archived BLS CPI releases and compare quotes around publication."""
import argparse
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .market_replay import QUOTE_COLUMNS, parse_quote, read_events, timestamp
from .market_sources import coinbase_minute_closes


BLS_ARCHIVE = "https://www.bls.gov/news.release/archives/"
MAX_RELEASE_BYTES = 4_000_000
MAX_QUOTE_AGE = timedelta(seconds=30)
WINDOWS_MINUTES = (1, 5, 15)
EMBARGO = re.compile(
    r"embargoed until\s+(\d{1,2}:\d{2})\s+([ap])\.m\.\s+\(ET\)\s+"
    r"[A-Za-z]+,\s+([A-Za-z]+ \d{1,2}, \d{4})\s+(USDL-[\d-]+)", re.I
)
CHANGE = r"(?:((?:increased|rose|decreased|fell|declined))\s+(\d+(?:\.\d+)?)\s+percent|(unchanged|was unchanged))"
MONTHLY = re.compile(r"Consumers \(CPI-U\)\s+" + CHANGE, re.I)
ANNUAL = re.compile(r"Over the last 12 months, the all items index\s+" + CHANGE, re.I)
PERIOD = re.compile(r"CONSUMER PRICE INDEX\s*[-–—]\s*([A-Z]+ \d{4})")


class ReleaseText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_pre = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self.in_pre = True
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "pre":
            self.in_pre = False

    def handle_data(self, data):
        if self.in_pre:
            self.parts.append(data)


@dataclass(frozen=True)
class CpiRelease:
    source_url: str
    release_id: str
    observation_month: str
    published_at_utc: datetime
    monthly_change_percent_sa: Decimal
    annual_change_percent_nsa: Decimal | None

    def as_of(self, at):
        if at.tzinfo is None:
            raise ValueError("As-of time requires a UTC offset")
        return self if at >= self.published_at_utc else None


def signed_change(match):
    direction, raw_value, unchanged = match.groups()
    if unchanged:
        return Decimal(0)
    value = Decimal(raw_value)
    return -value if direction.lower() in ("decreased", "fell", "declined") else value


def parse_cpi_release(html, release_date):
    parser = ReleaseText()
    parser.feed(html)
    text = " ".join("".join(parser.parts).split())
    embargo = EMBARGO.search(text)
    period = PERIOD.search(text)
    if not embargo or not period or embargo.end() > period.start():
        raise ValueError("BLS archive is missing the CPI heading or printed ET embargo time")
    clock, meridiem, printed_date, release_id = embargo.groups()
    local = datetime.strptime(f"{printed_date} {clock} {meridiem.upper()}M", "%B %d, %Y %I:%M %p")
    if local.date() != release_date:
        raise ValueError("BLS embargo date does not match the requested archive date")

    summary = text[period.end():period.end() + 4000]
    lead = summary[:1200]
    monthly = MONTHLY.search(lead)
    annual = ANNUAL.search(lead)
    no_annual = re.search(
        r"BLS cannot publish 12-month percent changes for " + re.escape(period.group(1)),
        summary, re.I,
    )
    if not monthly or (annual is None and no_annual is None) or (annual and monthly.end() > annual.start()):
        raise ValueError("BLS archive is missing the expected headline CPI changes")
    observation = datetime.strptime(period.group(1).title(), "%B %Y").date()
    return CpiRelease(
        BLS_ARCHIVE + release_date.strftime("cpi_%m%d%Y.htm"), release_id,
        observation.strftime("%Y-%m"), local.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc),
        signed_change(monthly), signed_change(annual) if annual else None,
    )


def fetch_bls_html(url):
    request = Request(url, headers={"Accept": "text/html", "User-Agent": "SwayzMarketResearch/1"})
    with urlopen(request, timeout=15) as response:
        payload = response.read(MAX_RELEASE_BYTES + 1)
    if len(payload) > MAX_RELEASE_BYTES:
        raise ValueError("BLS archive exceeded the size limit")
    return payload.decode("utf-8")


def fetch_cpi_release(release_date):
    url = BLS_ARCHIVE + release_date.strftime("cpi_%m%d%Y.htm")
    return parse_cpi_release(fetch_bls_html(url), release_date)


def market_reaction(release, quotes):
    published = release.published_at_utc
    cutoffs = [published + timedelta(minutes=minutes) for minutes in WINDOWS_MINUTES]
    before = None
    after = [None] * len(cutoffs)
    for at, quote in read_events(quotes, QUOTE_COLUMNS, parse_quote, "quotes"):
        midpoint = (quote.bid + quote.ask) / 2
        if at < published:
            if published - at <= MAX_QUOTE_AGE:
                before = at, midpoint
            continue
        for index, cutoff in enumerate(cutoffs):
            if timedelta(0) <= cutoff - at <= MAX_QUOTE_AGE:
                after[index] = at, midpoint

    results = []
    for minutes, cutoff, observed in zip(WINDOWS_MINUTES, cutoffs, after):
        result = {"minutes_after_release": minutes, "cutoff_utc": cutoff}
        if before is None or observed is None:
            result["status"] = "missing_fresh_quote"
        else:
            after_at, after_midpoint = observed
            result.update(status="observed", quote_at_utc=after_at, midpoint=after_midpoint,
                          midpoint_change_percent=(after_midpoint / before[1] - 1) * 100)
        results.append(result)
    baseline = None if before is None else {"quote_at_utc": before[0], "midpoint": before[1]}
    return {"pre_release": baseline, "post_release": results}


def coinbase_trade_reaction(release, product):
    return coinbase_trade_window(release.published_at_utc, product)


def coinbase_trade_window(published, product):
    cutoffs = [published + timedelta(minutes=minutes) for minutes in WINDOWS_MINUTES]
    closes = coinbase_minute_closes(product, published - timedelta(minutes=1), cutoffs[-1])
    baseline = closes.get(published)
    results = []
    for minutes, cutoff in zip(WINDOWS_MINUTES, cutoffs):
        close = closes.get(cutoff)
        row = {"minutes_after_release": minutes, "cutoff_utc": cutoff, "close": close}
        if baseline is None or close is None:
            row["status"] = "missing_candle"
        else:
            row.update(status="observed", price_change_percent=(close / baseline - 1) * 100)
        results.append(row)
    return {
        "source": "Coinbase Exchange", "product": product, "price_type": "one_minute_trade_close",
        "pre_release": {"minute_ended_at_utc": published, "close": baseline},
        "post_release": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_date", type=date.fromisoformat, help="BLS publication date in YYYY-MM-DD")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--as-of", type=timestamp, help="Return only data published by this time")
    mode.add_argument("--quotes", type=Path, help="Optional bid/ask CSV for the market reaction")
    mode.add_argument("--coinbase-product", help="Use historical Coinbase one-minute trade closes, e.g. BTC-USD")
    args = parser.parse_args()
    try:
        release = fetch_cpi_release(args.release_date)
        if args.as_of is not None and release.as_of(args.as_of) is None:
            print(json.dumps({"available": False}))
            return
        result = {"available": True, "release": asdict(release)}
        if args.quotes is not None:
            with args.quotes.open(encoding="utf-8-sig", newline="") as stream:
                result["market_reaction"] = market_reaction(release, stream)
        elif args.coinbase_product is not None:
            result["market_reaction"] = coinbase_trade_reaction(release, args.coinbase_product)
    except (OSError, ValueError, OverflowError) as error:
        parser.error(str(error))
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
