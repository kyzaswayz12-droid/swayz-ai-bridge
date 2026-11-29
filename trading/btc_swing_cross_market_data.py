"""Normalize official stock, dollar and Treasury series with availability timestamps."""
from bisect import bisect_right
import csv
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite, log1p
import re
from zoneinfo import ZoneInfo

from .pretraining import FINAL_TEST_FROM

EASTERN = ZoneInfo("America/New_York")
START = date(2023, 12, 18)
FINAL_AT = int(datetime.combine(FINAL_TEST_FROM, time(), timezone.utc).timestamp())
CASH_HOLIDAYS = set("""
2024-01-01 2024-01-15 2024-02-19 2024-03-29 2024-05-27 2024-06-19 2024-07-04
2024-09-02 2024-11-28 2024-12-25
2025-01-01 2025-01-09 2025-01-20 2025-02-17 2025-04-18 2025-05-26 2025-06-19
2025-07-04 2025-09-01 2025-11-27 2025-12-25
2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03
""".split())
EARLY_CLOSE = set("2024-07-03 2024-11-29 2024-12-24 2025-07-03 2025-11-28 2025-12-24".split())
FEATURES_BY_SOURCE = {
    "nasdaq100": ("nasdaq_last_session_return_bps", "nasdaq_five_session_return_bps",
                  "log_nasdaq_hours_since_available", "nasdaq_cash_session_open"),
    "broad_dollar": ("dollar_last_release_return_bps", "log_dollar_hours_since_release"),
    "treasury_2y": ("treasury_2y_one_observation_change_bps", "treasury_2y_five_observation_change_bps",
                    "log_treasury_2y_hours_since_available"),
}


def at_local(day, hour, minute=0):
    return int(datetime.combine(day, time(hour, minute), EASTERN).timestamp())


def observed_in_scope(day):
    return START <= day < FINAL_TEST_FROM


def number(raw):
    if raw.strip() in ("", ".", "ND", "N/A", "-"):
        return None
    value = float(raw.strip().replace(",", ""))
    if not isfinite(value):
        raise ValueError("Invalid official market value")
    return value


def nasdaq_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["observation_date"])
            if observed_in_scope(day) and (value := number(row["NASDAQ100"])) is not None:
                available = 17 if day.isoformat() not in EARLY_CLOSE else 14
                yield {"observed_date": day.isoformat(), "available_at": at_local(day, available), "value": value}


def treasury_rows(paths):
    for path in paths:
        with path.open(newline="", encoding="utf-8-sig") as stream:
            for row in csv.DictReader(stream):
                day = datetime.strptime(row["Date"], "%m/%d/%Y").date()
                available = at_local(day + timedelta(days=1), 0)
                if observed_in_scope(day) and available < FINAL_AT and (value := number(row["2 Yr"])) is not None:
                    yield {"observed_date": day.isoformat(), "available_at": available, "value": value}


def dollar_archive(path):
    """Retain the last available observation in an original, dated H.10 release."""
    from lxml import html

    page = html.fromstring(path.read_bytes())
    release = re.search(r"Release Date:\s*([A-Za-z]+ \d{1,2}, \d{4})", page.text_content())
    if release is None:
        raise ValueError(f"Missing H.10 date in {path.name}")
    day = datetime.strptime(release[1], "%B %d, %Y").date()
    if not observed_in_scope(day) or path.stem != "h10_" + day.strftime("%Y%m%d"):
        raise ValueError("H.10 release differs from requested development date")
    for table in page.xpath("//table"):
        for row in table.xpath(".//tr[th]"):
            key = row.xpath("./th[1]")[0].text_content().strip()
            if key != "1) BROAD":
                continue
            indices = row.xpath("./td")[1:]
            dates = table.xpath(".//thead//th[starts-with(@id,'a')]")[2:]
            if len(indices) != len(dates) or len(dates) != 5:
                raise ValueError("Malformed H.10 broad-index row")
            monday = day - timedelta(days=day.weekday() + 7)
            available = at_local(day, 16, 15)
            entries = []
            for offset, (cell, heading) in enumerate(zip(indices, dates, strict=True)):
                observed = monday + timedelta(days=offset)
                found = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2})", heading.text_content().strip())
                if not found or found[1][:3] != observed.strftime("%b") or int(found[2]) != observed.day:
                    raise ValueError("Archived H.10 observation date differs from prior week")
                value = number(cell.text_content())
                if value is not None:
                    entries.append({"observed_date": observed.isoformat(), "available_at": available,
                                    "value": value, "release_date": day.isoformat(),
                                    "source": f"https://www.federalreserve.gov/releases/h10/{day:%Y%m%d}/"})
            if entries:
                return entries[-1]
    raise ValueError("H.10 broad dollar index missing")


def cash_session_open(at):
    now = datetime.fromtimestamp(at, EASTERN)
    day = now.date().isoformat()
    close = time(13 if day in EARLY_CLOSE else 16)
    return now.weekday() < 5 and day not in CASH_HOLIDAYS and time(9, 30) <= now.time() < close


def timeline(raw):
    data = {}
    for name in FEATURES_BY_SOURCE:
        rows = sorted(raw[name], key=lambda row: row["available_at"])
        stamps = [row["available_at"] for row in rows]
        if not stamps or len(stamps) != len(set(stamps)):
            raise ValueError(f"Missing or duplicate market data for {name}")
        if any(date.fromisoformat(row["observed_date"]) >= FINAL_TEST_FROM or row["available_at"] >= FINAL_AT
               for row in rows):
            raise ValueError("Final-test observations remain reserved")
        data[name] = stamps, rows
    return data


def features(series, at):
    output = {}
    for name, (stamps, rows) in series.items():
        lag = 1 if name == "broad_dollar" else 5
        i = bisect_right(stamps, at) - 1
        if i < lag:
            return None
        latest = rows[i]["value"]
        change = (lambda prev: (latest - prev) * 100) if name == "treasury_2y" else (
            lambda prev: (latest / prev - 1) * 10_000)
        age = log1p((at - stamps[i]) / 3600)
        vals = (change(rows[i-1]["value"]), age) if name == "broad_dollar" else (
            change(rows[i-1]["value"]), change(rows[i-5]["value"]), age)
        if name == "nasdaq100":
            vals += (float(cash_session_open(at)),)
        output[name] = vals
    return output
