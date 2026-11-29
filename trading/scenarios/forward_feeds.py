"""Join point-in-time connector records for the registered research scenarios."""

import hashlib
import json

from .common import catalog
from .evidence import CONDITIONS, net
from .forward_ledger import decide, encode, number, resolve

# Names are normalized connector capabilities, not venue API credentials or subscriptions.
GROUP = {
    "H": "btc.hourly",
    "T": "btc.trades btc.intraday",
    "I": "btc.intraday sessions.calendar",
    "B": "btc.depth btc.aggressor_trades",
    "O": "btc.order_events btc.aggressor_trades",
    "V": "coinbase.depth kraken.depth venue.latency",
    "D": "asset.daily cash.daily",
}
SPECIAL = {
    26: "btc.intraday equity_index.intraday sessions.calendar",
    29: "btc.aggressor_trades sessions.calendar",
    49: "btc.depth btc.aggressor_trades queue.bounds",
    50: "btc.depth btc.aggressor_trades queue.bounds inventory.limits",
    51: "coinbase.depth kraken.depth paper.arrival",
    59: "coinbase.depth kraken.depth paper.arrival",
    54: "coinbase.depth kraken.depth venue.latency prefunded.inventory",
    56: "coinbase.depth kraken.depth coinbase.aggressor_trades kraken.aggressor_trades",
    57: "coinbase.depth kraken.depth coinbase.trades kraken.trades",
    58: "coinbase.depth kraken.depth coinbase.aggressor_trades kraken.aggressor_trades",
    61: "btc.hourly QQQ.hourly",
    62: "btc.hourly QQQ.hourly semiconductors.hourly",
    63: "btc.hourly dollar_index.hourly",
    64: "btc.hourly treasury_yields.hourly",
    65: "btc.hourly gold.hourly",
    66: "btc.hourly ETH-USD.hourly",
    67: "btc.hourly crypto_basket.hourly",
    68: "btc.hourly equity_index.hourly",
    69: "btc.hourly miner_basket.hourly equity_index.hourly",
    70: "btc_usd.hourly btc_gbp.hourly gbp_usd.hourly",
    71: "us_cpi.first_release us_cpi.prior_consensus btc.depth",
    72: "us_jobs.first_release us_jobs.prior_consensus btc.depth",
    73: "policy_rate.first_release policy_rate.prior_consensus btc.depth",
    74: "central_bank.statement central_bank.conference btc.depth",
    75: "uk_cpi.first_release uk_cpi.prior_consensus gbp_usd.quotes gold_gbp.quotes",
    76: "retail_sales.first_release retail_sales.prior_consensus treasury_yields.intraday equity_index.quotes",
    77: "oil_inventory.first_release oil_inventory.prior_consensus oil_contract.quotes",
    78: "earnings.first_release earnings.prior_consensus guidance.first_release equity.quotes",
    79: "company.first_release company.prior_consensus equity.quotes",
    80: "macro.first_release instrument.quotes",
    81: "gold.intraday sessions.calendar",
    82: "gold.intraday silver.quotes",
    83: "oil_contract.intraday sessions.calendar",
    84: "gbp_usd.quotes sessions.calendar",
    85: "uk_macro.first_release eur_gbp.quotes gbp_usd.quotes fx.conversion",
    86: "sector_etfs.intraday equity_index.intraday",
    87: "index.membership constituents.quotes equity_index.quotes",
    88: "sector.membership equity.quotes sector_etf.quotes",
    89: "equity.intraday sessions.calendar",
    90: "pair.quotes borrow.availability financing.rates",
    93: "universe.daily asset.daily cash.daily",
    96: "earnings.first_release earnings.prior_consensus universe.membership equity.daily",
    97: "gold.daily real_yields.daily",
    98: "near_contract.quotes far_contract.quotes futures.rolls futures.seasonality",
    99: "btc.daily gold.daily equity_index.daily cash.daily",
    100: "btc.daily cash.daily btc.execution_costs",
}


def requirements():
    return {
        sid: (SPECIAL.get(sid) or GROUP[row["feed"]]).split()
        for sid, row in catalog().items()
    }


def setup(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS frames(topic TEXT, event TEXT, known INTEGER, expires INTEGER,
            facts TEXT, features TEXT, source TEXT, PRIMARY KEY(topic,event));
      CREATE TABLE IF NOT EXISTS windows(event TEXT PRIMARY KEY, data TEXT, expiry INTEGER);
      CREATE TABLE IF NOT EXISTS admissions(event TEXT,sid INTEGER,state TEXT,reason TEXT,
                                             PRIMARY KEY(event,sid));
      CREATE TABLE IF NOT EXISTS connectors(event TEXT PRIMARY KEY, seq INTEGER UNIQUE REFERENCES decisions);
    """)


def word(r, k):
    v = r[k]
    if not isinstance(v, str) or not v.strip() or len(v) > 250:
        raise ValueError("Invalid " + k)
    return v


def clock(r, k):
    v = r[k]
    if type(v) is not int or v <= 0:
        raise ValueError("Invalid UTC second in " + k)
    return v


def put(db, table, fields, values, key_count):
    columns = fields.split()
    where = " AND ".join(k + "=?" for k in columns[:key_count])
    prior = db.execute(
        f"SELECT {','.join(columns)} FROM {table} WHERE {where}", values[:key_count]
    ).fetchone()
    if prior is not None:
        if tuple(prior) != tuple(values):
            raise ValueError("Conflicting immutable connector record")
    else:
        db.execute(
            f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            values,
        )


def handle(db, r, now, boundary, needs):
    kind = r["kind"]
    if kind == "bar":
        topic = word(r, "topic")
        at = clock(r, "closed_at")
        received = clock(r, "known_at")
        if (
            topic
            not in ("QQQ.hourly", "ETH-USD.hourly", "btc.hourly", "equity_index.hourly")
            or at % 3600
            or not boundary <= at - 3600 < at <= received <= now
        ):
            raise ValueError("Invalid or pre-arming closed bar")
        bar = {k: r[k] for k in ("open", "high", "low", "close")}
        if (
            not all(number(v) and v > 0 for v in bar.values())
            or not bar["low"]
            <= min(bar["open"], bar["close"])
            <= max(bar["open"], bar["close"])
            <= bar["high"]
        ):
            raise ValueError("Invalid hourly OHLC")
        if topic == "btc.hourly":
            if not number(r.get("volume")) or r["volume"] < 0:
                raise ValueError("BTC hourly bars require observed volume")
            bar["volume"] = r["volume"]
        put(db, "bars", "topic at received data", (topic, at, received, encode(bar)), 2)
        return "accepted"

    event = word(r, "event")
    if kind == "window":
        # One opportunity clock shared by any compatible scenario. Never enroll on a heartbeat.
        entry, due = clock(r, "entry"), clock(r, "exit")
        if not now < entry < due or not number(r["quantity"]) or r["quantity"] <= 0:
            raise ValueError("Invalid forward window")
        for k in ("instrument", "venue", "unit", "currency", "spec_version"):
            word(r, k)
        put(db, "windows", "event data expiry", (event, encode(r), entry), 1)
        return "accepted"
    if kind == "frame":
        topic, source = word(r, "topic"), word(r, "source")
        at, end = clock(r, "known_at"), clock(r, "valid_until")
        if (
            not boundary <= at <= now
            or not at < end
            or topic not in {t for ts in needs.values() for t in ts}
        ):
            raise ValueError("Unknown, pre-arming or future feed record")
        if r["quality"] not in ("complete", "incomplete"):
            raise ValueError("Unknown coverage")
        facts, features = r["facts"], r["features"]
        if (
            not isinstance(facts, dict)
            or not isinstance(features, dict)
            or not all(type(v) is bool for v in facts.values())
            or not all(number(v) for v in features.values())
        ):
            raise ValueError("Invalid feed facts or numerical features")
        # An incomplete frame can never enable the opportunity.
        if r["quality"] == "incomplete":
            end = at
        put(
            db,
            "frames",
            "topic event known expires facts features source",
            (topic, event, at, end, encode(facts), encode(features), source),
            2,
        )
        return "accepted"

    if kind == "opportunity":
        sid = r["id"]
        if type(sid) is not int or sid not in needs:
            raise ValueError("Unknown scenario")
        if db.execute("SELECT 1 FROM connectors WHERE event=?", (event,)).fetchone():
            raise ValueError("Duplicate connector event identity")
        entry, due = clock(r, "entry"), clock(r, "exit")
        if not boundary <= now < entry < due:
            raise ValueError("Missed decision window or inverted entry and exit")
        scope = [
            word(r, k)
            for k in ("instrument", "venue", "unit", "currency", "spec_version")
        ]
        quantity = r["quantity"]
        if not number(quantity) or quantity <= 0:
            raise ValueError("Invalid quantity")
        actions = r.get("actions")
        if actions is not None and (
            not isinstance(actions, dict)
            or set(actions) != {"policy", "comparator"}
            or any(
                action not in ("enter", "sit_out", "exit", "hold")
                for action in actions.values()
            )
        ):
            raise ValueError("Invalid paper action pair")
        facts, attributes, sources = {}, {}, {}
        for topic in needs[sid]:
            row = db.execute(
                "SELECT * FROM frames WHERE topic=? AND event=?",
                (topic, r.get("_frame_event", event)),
            ).fetchone()
            if row is None:
                return "waiting"
            if not row["known"] <= now < row["expires"]:
                raise ValueError("Stale or incomplete feed " + topic)
            for k, v in json.loads(row["facts"]).items():
                if "_frame_event" in r:
                    prefix = f"s{sid}."
                    if not k.startswith(prefix):
                        continue
                    k = k[len(prefix) :]
                if k in facts and facts[k] != v:
                    raise ValueError("Conflicting observed facts")
                facts[k] = v
            for k, v in json.loads(row["features"]).items():
                attributes[topic + "/" + k] = v
            sources[topic] = [row["source"], row["known"], row["expires"]]
        required = CONDITIONS.get(sid, ("registered_trigger",))
        if not all(k in facts for k in required):
            raise ValueError("Required signal-time facts absent")
        attributes.update({"fact/" + k: float(facts[k]) for k in required})
        decide(
            db,
            sid=sid,
            scope=["connector", *scope, quantity],
            event=event,
            now=now,
            entry=entry,
            due=due,
            features=attributes,
            plan={
                "source": "connector",
                "venue": scope[1],
                **({"actions": actions} if actions is not None else {}),
                "evidence": sources,
                "facts": facts,
                "quantity": quantity,
                "registered_trigger": all(facts[k] for k in required),
            },
        )
        seq = db.execute(
            "SELECT seq FROM decisions WHERE event=? AND sid=? AND json_extract(plan,'$.source')='connector'",
            (event, sid),
        ).fetchone()[0]
        db.execute("INSERT INTO connectors VALUES (?,?)", (event, seq))
        return "accepted"

    if kind == "outcome":
        row = db.execute(
            "SELECT d.* FROM connectors c JOIN decisions d USING(seq) WHERE c.event=?",
            (event,),
        ).fetchone()
        if row is None:
            return "waiting" if clock(r, "known_at") >= now - 86400 else "unmatched"
        at = clock(r, "known_at")
        if not row["due"] <= at <= now:
            raise ValueError("Outcome received before maturity or from the future")
        if db.execute("SELECT 1 FROM outcomes WHERE seq=?", (row["seq"],)).fetchone():
            raise ValueError("Outcome already sealed")
        source = word(r, "source")
        if r["coverage"] == "incomplete":
            resolve(
                db,
                row,
                now,
                "incomplete",
                {"reason": word(r, "reason"), "source": source},
            )
        elif r["coverage"] == "complete":
            resolve(
                db,
                row,
                now,
                "complete",
                {
                    "source": source,
                    "known_at": at,
                    "policy": r["policy"],
                    "comparator": r["comparator"],
                },
                net(r["policy"]),
                net(r["comparator"]),
            )
        else:
            raise ValueError("Unknown outcome coverage")
        return "accepted"
    raise ValueError("Unknown connector message type")


def enroll(db, now, boundary, needs):
    for window in db.execute("SELECT * FROM windows").fetchall():
        base = window["event"]
        raw = json.loads(window["data"])
        available = db.execute(
            "SELECT facts FROM frames WHERE event=?", (base,)
        ).fetchall()
        declared = {
            key.split(".", 1)[0] for row in available for key in json.loads(row[0])
        }
        for sid in needs:
            if f"s{sid}" not in declared:
                continue
            if db.execute(
                "SELECT 1 FROM admissions WHERE event=? AND sid=?", (base, sid)
            ).fetchone():
                continue
            reason = ""
            try:
                if now >= window["expiry"]:
                    raise ValueError(
                        "Window expired before all required feeds were ready"
                    )
                result = handle(
                    db,
                    dict(
                        raw,
                        kind="opportunity",
                        id=sid,
                        event=f"{base}#{sid}",
                        _frame_event=base,
                    ),
                    now,
                    boundary,
                    needs,
                )
                if result == "waiting":
                    continue
            except (ValueError, KeyError, TypeError) as err:
                result, reason = "skipped", str(err)
            db.execute(
                "INSERT INTO admissions VALUES (?,?,?,?)", (base, sid, result, reason)
            )
        if now >= window["expiry"]:
            db.execute("DELETE FROM windows WHERE event=?", (base,))


def ingest(db, inbox, now, boundary, *, deferred=()):
    needs = {k: v for k, v in requirements().items() if k not in deferred}
    work = []
    seen = {r[0] for r in db.execute("SELECT name FROM messages")}
    for path in inbox.glob("*.json"):
        if path.name in seen or path.is_symlink() or not path.is_file():
            continue
        try:
            if path.stat().st_size > 131072:
                raise ValueError("Message exceeds 128 KiB")
            payload = path.read_bytes()
            if path.stem != hashlib.sha256(payload).hexdigest():
                raise ValueError("Filename must match SHA256 of immutable message")
            r = json.loads(payload)
            if not isinstance(r, dict) or any(k.startswith("_") for k in r):
                raise ValueError("Expected a connector object")
            rank = {
                "frame": 0,
                "bar": 0,
                "window": 1,
                "opportunity": 1,
                "outcome": 2,
            }.get(r.get("kind"), 3)
            work.append((rank, path.name, r))
        except (ValueError, TypeError) as err:
            db.execute(
                "INSERT INTO messages VALUES (?,?,?)", (path.name, "rejected", str(err))
            )
    for phase in (0, 1, 2, 3):
        for rank, name, r in sorted(work, key=lambda item: (item[0], item[1])):
            if phase != rank:
                continue
            db.execute("SAVEPOINT message")
            try:
                result = handle(db, r, now, boundary, needs)
                reason = ""
            except (ValueError, TypeError, KeyError, OverflowError) as err:
                db.execute("ROLLBACK TO message")
                result, reason = "rejected", str(err)
            finally:
                db.execute("RELEASE message")
            if result != "waiting":
                db.execute(
                    "INSERT INTO messages VALUES (?,?,?)", (name, result, reason)
                )
        if phase == 1:
            enroll(db, now, boundary, needs)
