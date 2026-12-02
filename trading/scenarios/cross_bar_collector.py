"""Publish immutable completed ETH and QQQ hours to the forward scenario inbox."""
import hashlib
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .session_calendar import NY, session

HOUR = 3600
INBOX = Path("/var/lib/swayz-scenario-inbox")
STATE = Path("/var/lib/swayz-cross-bars")


def get(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=15) as response:
        return json.load(response)


def record(topic, close, prices, volume, source):
    o, h, l, c = map(float, prices)
    v = float(volume)
    if not all(math.isfinite(x) and x > 0 for x in (o, h, l, c, v)):
        raise ValueError("invalid price or volume")
    if not l <= min(o, c) <= max(o, c) <= h:
        raise ValueError("invalid range")
    return dict(kind="bar", topic=topic, closed_at=close, open=o, high=h, low=l,
                close=c, volume=v, source=source)


def eth(closed):
    data = get("https://api.kraken.com/0/public/OHLC?pair=ETHUSD&interval=60")
    if data["error"]:
        raise ValueError("Kraken OHLC unavailable")
    # Kraken includes the currently forming candle as its final row.
    rows = data["result"]["XETHZUSD"][:-1]
    for r in rows:
        end = int(r[0]) + HOUR
        if end % HOUR == 0 and closed - 6 * HOUR <= end <= closed and float(r[6]) > 0:
            yield record("ETH-USD.hourly", end, r[1:5], r[6], "kraken-ETHUSD-trades")


def qqq(closed):
    start = closed - HOUR
    hours = session(datetime.fromtimestamp(start, NY).date())
    if not hours or not hours[1] <= start < closed <= hours[2]:
        return
    stamp = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    query = urlencode(dict(symbols="QQQ", feed="iex", adjustment="raw", timeframe="1Min",
                           start=stamp(start), end=stamp(closed - 1), limit=100))
    data = get("https://data.alpaca.markets/v2/stocks/bars?" + query,
               {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"],
                "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]})
    rows = data["bars"].get("QQQ", [])
    times = [datetime.fromisoformat(r["t"].replace("Z", "+00:00")).timestamp() for r in rows]
    if times != list(range(start, closed, 60)) or data.get("next_page_token"):
        return
    for r in rows:
        record("QQQ.hourly", closed, [r[k] for k in "ohlc"], r["v"], "iex")
    yield record("QQQ.hourly", closed, (rows[0]["o"], max(r["h"] for r in rows),
                 min(r["l"] for r in rows), rows[-1]["c"]), sum(r["v"] for r in rows),
                 "alpaca-iex-QQQ-60-observed-minutes")


def create_once(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(payload)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(out.name, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(out.name)


def publish(row, received, state=STATE, inbox=INBOX):
    # First receipt wins even after a crash or a vendor correction.
    saved = state / f"{row['topic']}-{row['closed_at']}.json"
    create_once(saved, json.dumps(dict(row, known_at=received), allow_nan=False).encode())
    payload = saved.read_bytes()
    create_once(inbox / (hashlib.sha256(payload).hexdigest() + ".json"), payload)


def main():
    closed = int(time.time()) // HOUR * HOUR
    errors = []
    for feed in (eth, qqq):
        try:
            rows = list(feed(closed))
            received = int(time.time())
            for row in rows:
                publish(row, received)
            print(feed.__name__, len(rows), "completed bars available")
        except (OSError, KeyError, ValueError, TypeError, IndexError) as exc:
            errors.append(feed.__name__ + ": " + type(exc).__name__)
    if errors:
        sys.exit(", ".join(errors))


if __name__ == "__main__":
    main()
