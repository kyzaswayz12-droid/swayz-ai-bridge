"""BTC paper screens using only receipt-timed prints and covered one-minute books."""

import csv
import gzip
import json
import math
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median

from trading.depth_replay import VENUES
from trading.live_paper_score import _ARCHIVE, trade_path

from .forward_btc import mid
from .forward_ledger import decide, encode

MINUTE = 60
BAND = math.log1p(0.001)


@dataclass
class MinutePrints:
    ids: set = field(default_factory=set)
    bands: Counter = field(default_factory=Counter)
    volume: float = 0.0
    notional: float = 0.0
    square_size: float = 0.0

    signed: bool = True
    buy: float = 0
    sell: float = 0
    buy_high: float | None = None
    sell_low: float | None = None
    buy_high_qty: float = 0
    sell_low_qty: float = 0
    largest_buy: float = 0

    def add(self, trade_id, price, size, side):
        if side == "buy":
            self.buy += size
            self.largest_buy = max(self.largest_buy, size)
            if self.buy_high is None or price > self.buy_high:
                self.buy_high, self.buy_high_qty = price, size
            elif price == self.buy_high:
                self.buy_high_qty += size
        elif side == "sell":
            self.sell += size
            if self.sell_low is None or price < self.sell_low:
                self.sell_low, self.sell_low_qty = price, size
            elif price == self.sell_low:
                self.sell_low_qty += size
        else:
            self.signed = False
        self.ids.add(trade_id)
        self.bands[math.floor(math.log(price) / BAND)] += size
        self.volume += size
        self.notional += price * size
        self.square_size += size * size


def collect_prints(db, captures):
    """Reconcile trade detail with the already proven coverage and volume of each minute."""
    files = defaultdict(list)
    for path in captures.glob("*.book.csv.gz"):
        match = _ARCHIVE.fullmatch(path.name)
        if match and trade_path(path).is_file():
            files[match[1]].append((int(match[2]), trade_path(path)))
    for venue, archives in files.items():
        needed = dict(
            db.execute(
                """
            SELECT m.at,m.volume FROM marks m LEFT JOIN print_minutes p USING(venue,at)
            WHERE m.venue=? AND p.at IS NULL ORDER BY m.at""",
                (venue,),
            )
        )
        if not needed:
            continue
        clocks = sorted(needed)
        buckets = defaultdict(MinutePrints)
        invalid = set()
        archives.sort()
        for index, (start, path) in enumerate(archives):
            opened = start // 1000000
            end = opened + 3601
            if index + 1 < len(archives):
                end = min(end, archives[index + 1][0] // 1000000)
            low = bisect_right(clocks, opened)
            high = bisect_right(clocks, end + MINUTE)
            if low == high:
                continue
            try:
                with gzip.open(path, "rt", newline="") as source:
                    for row in csv.DictReader(source):
                        at = (int(row["local_timestamp"]) // 60000000 + 1) * MINUTE
                        if at not in needed:
                            continue
                        bucket = buckets[at]
                        price, size = float(row["price"]), float(row["amount"])
                        trade_id = row["trade_id"]
                        if (
                            row["exchange"] != venue
                            or row["symbol"].replace("/", "-") != VENUES[venue]
                            or not trade_id
                            or trade_id in bucket.ids
                            or not all(
                                math.isfinite(x) and x > 0 for x in (price, size)
                            )
                        ):
                            invalid.add(at)
                            continue
                        bucket.add(trade_id, price, size, row.get("aggressor_side"))
            except FileNotFoundError:
                continue
        for at, volume in needed.items():
            bucket = buckets[at]
            if at not in invalid and math.isclose(bucket.volume, volume, rel_tol=1e-10):
                if bucket.signed and bucket.ids:
                    db.execute(
                        "INSERT OR IGNORE INTO signed_flow VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            venue,
                            at,
                            bucket.buy,
                            bucket.sell,
                            bucket.buy_high,
                            bucket.sell_low,
                            bucket.largest_buy,
                            bucket.buy_high_qty,
                            bucket.sell_low_qty,
                        ),
                    )
                db.execute(
                    "INSERT INTO print_minutes VALUES (?,?,?,?,?,?)",
                    (
                        venue,
                        at,
                        len(bucket.ids),
                        bucket.notional,
                        bucket.square_size,
                        encode(bucket.bands),
                    ),
                )


def mode_price(rows):
    histogram = Counter()
    for row in rows:
        histogram.update({int(k): v for k, v in json.loads(row["bands"]).items()})
    if histogram:
        band = min(histogram, key=lambda k: (-histogram[k], k))
        return math.exp(band * BAND)


def print_setups(db, venue, last, rows):
    prices = [mid(json.loads(r["book"])) for r in rows]
    current = rows[-1]
    volume = current["volume"]
    if not volume:
        return
    concentration = current["square_size"] / volume**2
    previous = [r for r in rows[-16:-1] if r["volume"] > 0]
    if (
        previous
        and prices[-1] > max(prices[-6:-1])
        and volume >= median(r["volume"] for r in previous)
    ):
        threshold = median(r["square_size"] / r["volume"] ** 2 for r in previous)
        yield 17, {
            "registered_signal": float(concentration < threshold),
            "concentration": concentration,
            "prints": current["prints"],
            "volume": volume,
        }, {}

    older, recent = mode_price(rows[-30:-15]), mode_price(rows[-15:])
    if older is not None and recent is not None:
        if recent >= older and prices[-2] >= older and prices[-1] > prices[-2]:
            yield 20, {
                "registered_signal": float(recent > older and prices[-1] >= recent),
                "band_change_bps": 10000 * (recent / older - 1),
                "distance_bps": 10000 * (prices[-1] / recent - 1),
            }, {}
        if prices[-1] < recent and abs(prices[-1] / prices[-16] - 1) < 0.0005:
            yield 38, {"distance_bps": 10000 * (recent / prices[-1] - 1)}, {
                "target_price": recent
            }

    # Last completed minute belongs to the UTC session in which its prints occurred.
    start = (last - 1) // 86400 * 86400
    prior_end = last - 3 * MINUTE
    if prior_end < start:
        return
    n, value, volume = db.execute(
        """
        SELECT count(*),coalesce(sum(p.notional),0),coalesce(sum(m.volume),0)
        FROM print_minutes p JOIN marks m USING(venue,at)
        WHERE venue=? AND at>? AND at<=?""",
        (venue, start, prior_end),
    ).fetchone()
    if n != (prior_end - start) // MINUTE:
        return
    vwaps = []
    for r in rows[-3:]:
        value += r["notional"]
        volume += r["volume"]
        if volume == 0:
            return
        vwaps.append(value / volume)
    if prices[-3] <= vwaps[0] and prices[-2] > vwaps[1]:
        yield 37, {
            "registered_signal": float(prices[-1] > vwaps[2]),
            "vwap_distance_bps": 10000 * (prices[-1] / vwaps[2] - 1),
        }, {}


def fresh_setups(db, now):
    histories = {}
    for venue in VENUES:
        recent = db.execute(
            """
            SELECT * FROM print_minutes JOIN marks USING(venue,at)
            WHERE venue=? AND at BETWEEN ? AND ? ORDER BY at""",
            (venue, now - 600 - 29 * MINUTE, now),
        ).fetchall()
        if not recent or recent[-1]["at"] < now - 600:
            continue
        histories[venue] = {r["at"]: r for r in recent}
        last = recent[-1]["at"]
        rows = recent[-30:]
        if len(rows) == 30 and rows[0]["at"] == last - 29 * MINUTE:
            for sid, features, extra in print_setups(db, venue, last, rows):
                yield venue, last, sid, features, extra

    if len(histories) != 2:
        return
    shared = histories["coinbase"].keys() & histories["kraken"].keys()
    if not shared:
        return
    last = max(shared)
    if last < now - 600 or not all(
        t in shared for t in range(last - 29 * MINUTE, last, MINUTE)
    ):
        return
    volume = {
        venue: sum(
            history[t]["volume"] for t in range(last - 4 * MINUTE, last + 1, MINUTE)
        )
        for venue, history in histories.items()
    }
    total = sum(volume.values())
    if not total:
        return
    for venue, peer in (("coinbase", "kraken"), ("kraken", "coinbase")):
        other = histories[peer]
        share = volume[peer] / total
        move = (
            mid(json.loads(other[last]["book"]))
            / mid(json.loads(other[last - 5 * MINUTE]["book"]))
            - 1
        )
        if move > 0.0002 and (share > 0.8 or 0.4 <= share <= 0.6):
            yield venue, last, 57, {
                "registered_signal": float(share > 0.8),
                "peer_volume_share": share,
                "peer_move_bps": 10000 * move,
            }, {"possible_leader": peer}


def observe_prints(db, now, sizes, fees):
    entry = (now // MINUTE + 2) * MINUTE
    for venue, last, sid, features, extra in fresh_setups(db, now):
        for size in sizes:
            actions = (
                {"policy": "enter", "comparator": "enter"}
                if sid == 38
                else {"policy": "enter", "comparator": "sit_out"}
            )
            decide(
                db,
                sid=sid,
                scope=["print-minute-v1", venue, "BTC/USD", size, fees[venue]],
                event=str(last),
                now=now,
                entry=entry,
                due=entry + 10 * MINUTE,
                features=features,
                plan={
                    "source": "capture",
                    "known_at": last,
                    "venue": venue,
                    "quantity": size,
                    "fees": fees,
                    "policy": venue,
                    "actions": actions,
                    "comparator": venue if sid == 38 else "cash",
                    **extra,
                },
            )
