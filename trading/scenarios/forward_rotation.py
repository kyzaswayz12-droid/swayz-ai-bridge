"""One hourly observation and decision for a separate paper-only portfolio."""
import argparse
import json
import math
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

from .session_calendar import NY, session


PAIRS = {"BTC": "XBTUSD", "ETH": "ETHUSD", "EUR": "EURUSD", "GBP": "GBPUSD"}
FUNDS = ("QQQ", "SPY", "GLD", "SLV", "USO", "IEF")
FEES = {**dict.fromkeys(PAIRS, .008), **dict.fromkeys(FUNDS, .001)}
EXPANDED_PAIRS = {**PAIRS, "SOL": "SOLUSD", "XRP": "XRPUSD", "AUD": "AUDUSD"}
EXPANDED_EQUITIES = FUNDS + ("AAPL", "MSFT", "NVDA", "XLF", "XLE", "SMH")
EXPANDED_FEES = {**dict.fromkeys(EXPANDED_PAIRS, .008), **dict.fromkeys(EXPANDED_EQUITIES, .001)}
CAPITAL = 1000.0
HOUR = 3600


def fetch(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=8) as response:
        return json.load(response)


def quote(bid, ask, bidsize, asksize, at):
    values = [float(x) for x in (bid, ask, bidsize, asksize, at)]
    if not all(math.isfinite(x) and x > 0 for x in values) or values[1] < values[0]:
        raise ValueError("invalid quote")
    return values


def capture(pairs=PAIRS, equities=FUNDS):
    books, missing = {}, {}
    for symbol, pair in pairs.items():
        try:
            data = fetch("https://api.kraken.com/0/public/Depth?count=1&pair=" + pair)
            if data["error"]:
                raise ValueError("venue error")
            book, = data["result"].values()
            b, a = book["bids"][0], book["asks"][0]
            books[symbol] = quote(b[0], a[0], b[1], a[1], min(b[2], a[2]))
        except (URLError, OSError, ValueError, KeyError, IndexError) as exc:
            missing[symbol] = type(exc).__name__
    key, secret = os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
    if key and secret:
        try:
            data = fetch("https://data.alpaca.markets/v2/stocks/quotes/latest?feed=iex&symbols=" +
                         ",".join(equities), {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
            for symbol, q in data["quotes"].items():
                if symbol in equities:
                    books[symbol] = quote(q["bp"], q["ap"], q["bs"], q["as"],
                                          datetime.fromisoformat(q["t"].replace("Z", "+00:00")).timestamp())
        except (URLError, OSError, ValueError, KeyError) as exc:
            missing["IEX"] = type(exc).__name__
    else:
        missing["IEX"] = "credentials_unconfigured"
    return books, missing


def value(positions, books):
    if any(s != "cash" and s not in books for s in positions):
        return None
    return sum(q if s == "cash" else q * books[s][0] for s, q in positions.items())


def rebalance(positions, weights, books, fees=FEES):
    """Hold atomically if either leg exceeds the displayed top-of-book size."""
    if value(positions, books) is None:
        return positions, "held_market_unavailable"
    cash = positions.get("cash", 0)
    for symbol, units in positions.items():
        if symbol != "cash":
            bid, _, size, _, _ = books[symbol]
            if units > size:
                return positions, "insufficient_bid_size"
            cash += units * bid * (1 - fees[symbol])
    result = {}
    for symbol, weight in weights.items():
        if symbol == "cash":
            result[symbol] = cash * weight
        else:
            if symbol not in books:
                return positions, "target_unavailable"
            _, ask, _, size, _ = books[symbol]
            units = cash * weight / (ask * (1 + fees[symbol]))
            if units > size:
                return positions, "insufficient_ask_size"
            result[symbol] = units
    return result, "filled"


def tick(db, now, raw, missing, *, equities=FUNDS, fees=FEES):
    slot = now // HOUR
    books = {s: q for s, q in raw.items() if 0 <= now - q[4] <= 120}
    missing = {**missing, **{s: "stale_or_future" for s in raw.keys() - books.keys()}}
    hours = session(datetime.fromtimestamp(now, NY).date())
    for symbol in equities:
        if symbol in books and not (hours and hours[1] <= books[symbol][4] <= now < hours[2]):
            del books[symbol]
            missing[symbol] = "outside_regular_session"
    db.execute("CREATE TABLE IF NOT EXISTS rotation(slot INTEGER PRIMARY KEY, report TEXT NOT NULL)")
    with db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT slot,report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()
        if last and slot <= last[0]:
            if slot != last[0]:
                raise ValueError("clock moved backwards")
            return json.loads(last[1])
        prev = json.loads(last[1]) if last else {}
        adjacent = bool(last and last[0] == slot - 1 and abs(now-prev["observed_at"]-HOUR) <= 300)
        stats = prev.get("training", {})
        mids = {s: (q[0] + q[1]) / 2 for s, q in books.items()}
        regimes, forecasts = {}, {}
        for s, mid in mids.items():
            if adjacent and s in prev["mid"]:
                change = mid / prev["mid"][s] - 1
                if s in prev["regime"]:
                    key = s + "/" + prev["regime"][s]
                    n, total = stats.get(key, [0, 0])
                    stats[key] = [n + 1, total + change]
                regimes[s] = "up" if change > 0 else "down"
                n, total = stats.get(s + "/" + regimes[s], [0, 0])
                if n >= 30:
                    forecasts[s] = total / n
        accounts = {}
        for name, universe in (("crypto", ("BTC", "ETH")), ("all", tuple(fees)),
                               ("BTC_hold", ("BTC",)), ("BTC_ETH_hold", ("BTC", "ETH"))):
            prior = prev.get("accounts", {}).get(name, {})
            pos = prior.get("positions", {"cash": CAPITAL})
            original = pos.copy()
            before = value(pos, books)
            counterfactual = value(prior.get("pre_fill_positions", original), books)
            effect = before - counterfactual if adjacent and before is not None and counterfactual is not None else None
            status = "hold"
            target = prior.get("next_target", {})
            reason = "fixed_benchmark"
            if target and adjacent and set(target) != set(pos):
                pos, status = rebalance(pos, target, books, fees)
            if name.endswith("_hold"):
                next_target = {s: 1 / len(universe) for s in universe}
            else:
                held, = pos
                scores = {"cash": 0.0}
                for s in universe:
                    if s in forecasts:
                        scores[s] = forecasts[s]
                if held != "cash" and (held not in scores or before is None):
                    chosen = held
                else:
                    for s in scores:
                        if s != held:
                            for leg in (held, s):
                                if leg != "cash":
                                    bid, ask = books[leg][:2]
                                    scores[s] -= fees[leg] + (ask-bid)/(ask+bid)
                    chosen = held if scores[held] == max(scores.values()) else max(scores, key=scores.get)
                next_target = {chosen: 1.0}
                reason = ("held_quote_or_forecast_unavailable" if held != "cash" and
                          (held not in forecasts or before is None) else
                          "warming_up" if not any(s in forecasts for s in universe) else
                          "highest_expected_return_after_switch_costs")
            accounts[name] = {"positions": pos, "next_target": next_target, "fill": status,
                              "equity_bid_usd": value(pos, books), "pre_fill_positions": original,
                              "decision_reason": reason, "last_fill_vs_holding_usd": effect}
        report = {"observed_at": now, "mid": mids, "books": books, "unavailable": missing,
                  "training": stats, "regime": regimes, "forecast": forecasts, "accounts": accounts}
        db.execute("INSERT INTO rotation VALUES (?,?)", (slot, json.dumps(report, allow_nan=False)))
        return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    p.add_argument("--expanded", action="store_true", help="Use the broader paper research universe")
    args = p.parse_args()
    pairs, equities, fees = (EXPANDED_PAIRS, EXPANDED_EQUITIES, EXPANDED_FEES) if args.expanded else (PAIRS, FUNDS, FEES)
    books, missing = capture(pairs, equities)
    with sqlite3.connect(args.database, timeout=30) as db:
        print(json.dumps(tick(db, int(time.time()), books, missing, equities=equities, fees=fees)))


if __name__ == "__main__":
    main()
