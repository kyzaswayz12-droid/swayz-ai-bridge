"""Archive Treasury yields with the time each version was first seen by Swayz."""
import csv
import io
import math
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from urllib.request import urlopen


def observe(db, rows, received):
    today = datetime.fromtimestamp(received, timezone.utc).date()
    records = []
    for row in rows:
        day = date.fromisoformat(row["observation_date"])
        if not today - timedelta(days=45) <= day <= today:
            continue
        for series in ("DGS2", "DGS10"):
            if row[series] in ("", "."):
                continue
            rate = float(row[series])
            if not math.isfinite(rate):
                raise ValueError("invalid Treasury yield")
            records.append((series, day.isoformat(), rate, received))
    if not records:
        raise ValueError("no recent Treasury observations")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS yields(series TEXT, day TEXT, rate REAL, received INTEGER, PRIMARY KEY(series, day, received))")
        db.execute("BEGIN IMMEDIATE")
        for series, day, rate, seen in records:
            prior = db.execute("SELECT rate FROM yields WHERE series=? AND day=? ORDER BY received DESC LIMIT 1", (series, day)).fetchone()
            if prior != (rate,):
                db.execute("INSERT INTO yields VALUES(?,?,?,?)", (series, day, rate, seen))
    return max(row[1] for row in records)


if __name__ == "__main__":
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS2,DGS10"
    with urlopen(url, timeout=30) as response:
        payload = response.read(8_000_001)
    if len(payload) > 8_000_000:
        raise ValueError("oversize Treasury response")
    with sqlite3.connect("/var/lib/swayz-yields/observations.sqlite") as db:
        print("Latest observed Treasury date", observe(db, csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))), int(time.time())))
