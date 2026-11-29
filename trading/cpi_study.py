"""Compare BTC/USD price movements on CPI days with prior-week windows."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import re
from statistics import median
from zoneinfo import ZoneInfo

from .economic_events import WINDOWS_MINUTES, coinbase_trade_window, fetch_bls_html, fetch_cpi_release


ARCHIVE_INDEX = "https://www.bls.gov/bls/news-release/cpi.htm"
ARCHIVE_LINK = re.compile(r"/news\.release/archives/cpi_(\d{8})\.htm")
EASTERN = ZoneInfo("America/New_York")


class ArchiveDates(HTMLParser):
    def __init__(self):
        super().__init__()
        self.dates = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            link = dict(attrs).get("href") or ""
            match = ARCHIVE_LINK.fullmatch(link)
            if match:
                self.dates.add(datetime.strptime(match.group(1), "%m%d%Y").date())


def release_dates(html, year):
    archive = ArchiveDates()
    archive.feed(html)
    return sorted(day for day in archive.dates if day.year == year)


def comparison_time(released_at):
    eastern_time = released_at.astimezone(EASTERN)
    return (eastern_time - timedelta(days=7)).astimezone(timezone.utc)


def summaries(pairs):
    result = []
    for index, minutes in enumerate(WINDOWS_MINUTES):
        matched = []
        for pair in pairs:
            release_window = pair["release_window"]["post_release"][index]
            comparison_window = pair["comparison_window"]["post_release"][index]
            release_move = release_window.get("price_change_percent")
            comparison_move = comparison_window.get("price_change_percent")
            if release_move is not None and comparison_move is not None:
                matched.append((release_move, comparison_move))
        output = {"minutes": minutes, "matched_pairs": len(matched)}
        if matched:
            released, control = zip(*matched)
            output.update(
                release_median_absolute_percent=median(map(abs, released)),
                comparison_median_absolute_percent=median(map(abs, control)),
                release_moves_up=sum(move > 0 for move in released),
                release_larger_absolute_moves=sum(abs(a) > abs(b) for a, b in matched),
            )
        result.append(output)
    return result


def run_study(year, product):
    dates = release_dates(fetch_bls_html(ARCHIVE_INDEX), year)
    if not dates:
        raise ValueError(f"No archived BLS CPI releases found for {year}")

    records = []
    skipped = []
    for day in dates:
        try:
            release = fetch_cpi_release(day)
            published = release.published_at_utc
            control = comparison_time(published)
            release_window = coinbase_trade_window(published, product)
            comparison_window = coinbase_trade_window(control, product)
        except (OSError, OverflowError, ValueError) as error:
            skipped.append({"release_date": day, "reason": str(error)})
        else:
            records.append({"release": asdict(release), "comparison_time_utc": control,
                            "release_window": release_window, "comparison_window": comparison_window})
    return {
        "year_of_release": year, "product": product, "bls_archive": ARCHIVE_INDEX,
        "comparison_rule": "same Eastern time seven calendar days before each release",
        "archived_release_count": len(dates), "skipped_releases": skipped,
        "matched_summary": summaries(records), "events": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("year", type=int, help="Year of BLS publication")
    parser.add_argument("--coinbase-product", default="BTC-USD")
    args = parser.parse_args()
    try:
        report = run_study(args.year, args.coinbase_product)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, default=str, indent=2))


if __name__ == "__main__":
    main()
