"""Prospective paper research journal. Times are UTC Unix seconds."""

import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from statistics import mean

import numpy as np
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from trading.btc_swing_hybrid import network_outputs

# The September-November final test belongs to the frozen historical research.
AFTER_HOLDOUT = 1796083200
DAY = 86400
MIN_FIT = 120
MIN_NEW = 60
MIN_DAYS = 7
MIN_SHADOW = 60


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def database(path):
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    # Bound the learning store to 1 GiB. SQLite fails the write atomically at the limit.
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={2**30 // page_size}")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS marks(at INTEGER, venue TEXT, book TEXT, volume REAL,
                                     PRIMARY KEY(at,venue));
    CREATE TABLE IF NOT EXISTS unavailable(at INTEGER, venue TEXT, reason TEXT, PRIMARY KEY(at,venue));
    CREATE TABLE IF NOT EXISTS capture_progress(name TEXT PRIMARY KEY, scanned_through INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS print_minutes(
        venue TEXT, at INTEGER, prints INTEGER, notional REAL, square_size REAL, bands TEXT,
        PRIMARY KEY(venue,at));
    CREATE TABLE IF NOT EXISTS signed_flow(
        venue TEXT, at INTEGER, buy REAL, sell REAL, buy_high REAL, sell_low REAL, largest_buy REAL, buy_high_qty REAL, sell_low_qty REAL,
        PRIMARY KEY(venue,at));
    CREATE TABLE IF NOT EXISTS match_regimes(at INTEGER PRIMARY KEY,known INTEGER,up INTEGER,volatile INTEGER);
    CREATE TABLE IF NOT EXISTS adoption_months(cutoff INTEGER PRIMARY KEY,sealed INTEGER,family_count INTEGER,policy_hash TEXT);
    CREATE TABLE IF NOT EXISTS adoption_family(cutoff INTEGER, scope TEXT, report TEXT, PRIMARY KEY(cutoff,scope));
    CREATE TABLE IF NOT EXISTS adoption_attempts(scope TEXT,quarter TEXT,cutoff INTEGER,model TEXT,PRIMARY KEY(scope,quarter));
    CREATE TABLE IF NOT EXISTS burned_windows(scope TEXT,seq INTEGER,entry_at INTEGER,exit_at INTEGER,PRIMARY KEY(scope,seq));
    CREATE INDEX IF NOT EXISTS burned_scope_clock ON burned_windows(scope,exit_at);
    CREATE TABLE IF NOT EXISTS monthly_screen(
        month TEXT, scope TEXT, report TEXT, PRIMARY KEY(month,scope));
    CREATE TABLE IF NOT EXISTS messages(name TEXT PRIMARY KEY, status TEXT, reason TEXT);
    CREATE TABLE IF NOT EXISTS bars(topic TEXT, at INTEGER, received INTEGER, data TEXT,
                                    PRIMARY KEY(topic,at));
    CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY, scope TEXT, born INTEGER,
                       highwater INTEGER, status TEXT, artifact TEXT, review TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS model_role ON models(scope,status)
                      WHERE status IN ('candidate','incumbent');
    CREATE TABLE IF NOT EXISTS decisions(
       seq INTEGER PRIMARY KEY, scope TEXT, event TEXT, sid INTEGER, issued INTEGER,
       entry INTEGER, due INTEGER, features TEXT, plan TEXT, incumbent TEXT, candidate TEXT,
       prediction TEXT, UNIQUE(scope,event));
    CREATE INDEX IF NOT EXISTS decisions_scope ON decisions(scope,issued);
    CREATE TABLE IF NOT EXISTS outcomes(
       seq INTEGER PRIMARY KEY REFERENCES decisions, learned_at INTEGER,
       status TEXT, detail TEXT, policy REAL, control REAL);
    CREATE INDEX IF NOT EXISTS decisions_due ON decisions(due);
    CREATE TABLE IF NOT EXISTS model_examples(
        model TEXT REFERENCES models(id), phase TEXT CHECK(phase IN ('fit','review')),
        seq INTEGER REFERENCES decisions(seq), PRIMARY KEY(model,phase,seq));
    """)
    return db


def start(db, now):
    db.execute("INSERT OR IGNORE INTO settings VALUES ('armed',?)", (now,))
    return max(
        AFTER_HOLDOUT,
        db.execute("SELECT value FROM settings WHERE key='armed'").fetchone()[0],
    )


def predict(model, features):
    x = [features[k] for k in model["features"]]
    pred = np.asarray(network_outputs(model, x))
    advantage, downside = pred * model["target_scales"] + model["target_centers"]
    return [float(advantage), max(0.0, float(downside))]


def decide(db, *, sid, scope, event, now, entry, due, features, plan):
    if (
        not now < entry < due
        or plan.get("known_at", now) > now
        or not features
        or not all(number(x) for x in features.values())
    ):
        raise ValueError("Invalid prospective decision clock or features")
    if plan.get("source") in ("capture", "stage") or (
        len(scope) > 1 and scope[0] == "connector" and scope[1] == "BTC/USD"
    ):
        regime = db.execute(
            "SELECT * FROM match_regimes WHERE at=? AND known<=?",
            (now // 3600 * 3600, now),
        ).fetchone()
        if regime:
            plan = dict(
                plan,
                match_regime=[regime["up"], regime["volatile"]],
                regime_known=regime["known"],
            )
    scope = encode([sid, *scope, sorted(features)])
    if db.execute(
        "SELECT 1 FROM decisions WHERE scope=? AND event=?", (scope, event)
    ).fetchone():
        return
    preds = {"incumbent": [0.0, 0.0]}
    versions = {}
    for row in db.execute(
        "SELECT * FROM models WHERE scope=? AND status IN ('candidate','incumbent')",
        (scope,),
    ):
        model = json.loads(row["artifact"])
        preds[row["status"]] = predict(model, features)
        versions[row["status"]] = row["id"]
        if row["status"] == "candidate":
            preds["constant"] = model["target_centers"]
    # A tie defaults to the registered comparator. Keep this original choice after resolution.
    preds["choice"] = "policy" if preds["incumbent"][0] > 0 else "comparator"
    if "actions" in plan:
        preds["action"] = plan["actions"][preds["choice"]]
    db.execute(
        """INSERT INTO decisions(scope,event,sid,issued,entry,due,features,plan,
                  incumbent,candidate,prediction) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            scope,
            event,
            sid,
            now,
            entry,
            due,
            encode(features),
            encode(plan),
            versions.get("incumbent"),
            versions.get("candidate"),
            encode(preds),
        ),
    )


def resolve(db, row, now, status, detail, policy=None, control=None):
    if now < row["due"]:
        raise ValueError("Outcome is still in the future")
    if status == "complete":
        if not all(number(x) for x in (policy, control)):
            raise ValueError("Invalid net paper outcome")
        prediction = json.loads(row["prediction"])
        choice = prediction["choice"]
        better = (
            "policy"
            if policy > control
            else "comparator" if control > policy else "tie"
        )
        detail = dict(
            detail,
            better_choice=better,
            decision_choice=choice,
            regret_bps=max(policy, control)
            - (policy if choice == "policy" else control),
        )
        actions = json.loads(row["plan"]).get("actions", {})
        if set(actions.values()) == {"enter", "sit_out"}:
            edge = (
                policy - control if actions["policy"] == "enter" else control - policy
            )
            if edge == 0:
                detail["lesson"] = "tie"
            elif actions[choice] == "enter":
                detail["lesson"] = "selected_winner" if edge > 0 else "selected_loss"
            else:
                detail["lesson"] = "missed_winner" if edge > 0 else "avoided_loss"
    db.execute(
        "INSERT INTO outcomes VALUES (?,?,?,?,?,?)",
        (row["seq"], now, status, encode(detail), policy, control),
    )


def distinct_windows(rows):
    # One full holding window at a time, even if many signals arrive in a burst.
    last_end = -1
    for row in rows:
        if row["issued"] >= last_end:
            yield row
            last_end = row["due"]


def sufficient(rows, minimum):
    return len(rows) >= minimum and len({r["issued"] // DAY for r in rows}) >= MIN_DAYS


def targets(row):
    return [row["policy"] - row["control"], max(0.0, -row["policy"])]


def fit(rows):
    keys = sorted(json.loads(rows[0]["features"]))
    x = [[json.loads(r["features"])[k] for k in keys] for r in rows]
    y = [targets(r) for r in rows]
    xs, ys = StandardScaler().fit(x), StandardScaler().fit(y)
    nn = MLPRegressor(
        hidden_layer_sizes=(12,),
        activation="tanh",
        solver="lbfgs",
        alpha=1.0,
        max_iter=350,
        random_state=13,
    )
    nn.fit(xs.transform(x), ys.transform(y))
    return {
        "features": keys,
        "center": xs.mean_.tolist(),
        "scale": xs.scale_.tolist(),
        "target_centers": ys.mean_.tolist(),
        "target_scales": ys.scale_.tolist(),
        "trees": [],
        "layers": [
            {"weights": w.T.tolist(), "bias": b.tolist()}
            for w, b in zip(nn.coefs_, nn.intercepts_)
        ],
    }


def forecast_scores(rows):
    scores = {}
    for role in ("candidate", "incumbent", "constant"):
        errors, payoffs = [], []
        for r in rows:
            adv, risk = json.loads(r["prediction"])[role]
            a, d = targets(r)
            errors.append((abs(a - adv), abs(d - risk)))
            payoffs.append(r["policy"] if adv > 0 else r["control"])
        scores[role] = {
            "advantage_mae": mean(x[0] for x in errors),
            "downside_mae": mean(x[1] for x in errors),
            "net_bps": mean(payoffs),
        }
    return scores


def review(rows):
    scores = forecast_scores(rows)
    # A routing model can choose different venues within the same scenario and size.
    by_venue = defaultdict(list)
    for row in rows:
        plan = json.loads(row["plan"])
        venue = plan.get("venue")
        if venue is None and plan.get("source") == "connector":
            venue = json.loads(row["scope"])[3]
        if venue is None:
            venue = next(
                (
                    plan.get(k)
                    for k in ("policy", "comparator")
                    if plan.get(k) not in (None, "cash")
                ),
                "unspecified",
            )
        by_venue[venue].append(row)
    c = scores["candidate"]
    passed = all(
        c["advantage_mae"] < scores[k]["advantage_mae"]
        and c["downside_mae"] <= scores[k]["downside_mae"]
        and c["net_bps"] > scores[k]["net_bps"]
        for k in ("incumbent", "constant")
    )
    return {
        "passed": passed,
        "forward_windows": len(rows),
        "scores": scores,
        "scenario": rows[0]["sid"],
        "quantity": json.loads(rows[0]["plan"]).get("quantity"),
        "by_policy_venue": {
            venue: {"windows": len(group), "scores": forecast_scores(group)}
            for venue, group in by_venue.items()
        },
    }


def record_examples(db, model, phase, rows):
    db.executemany(
        "INSERT INTO model_examples VALUES (?,?,?)",
        ((model, phase, r["seq"]) for r in rows),
    )


def train(db, now, *, eligible=None, legacy=False):
    if not legacy and eligible is None:
        from .adoption import scheduled

        return scheduled(db, now)
    actions = []
    for (scope,) in db.execute("SELECT DISTINCT scope FROM decisions").fetchall():
        if eligible is not None and scope not in eligible:
            continue
        query = """SELECT d.*,o.policy,o.control,o.learned_at FROM decisions d JOIN outcomes o USING(seq)
                   WHERE scope=? AND o.status='complete' AND o.learned_at<=?"""
        candidate = db.execute(
            "SELECT * FROM models WHERE scope=? AND status='candidate'", (scope,)
        ).fetchone()
        if candidate and not legacy:
            continue
        if candidate:
            rows = list(
                distinct_windows(
                    db.execute(
                        query + " AND candidate=? ORDER BY issued,seq",
                        (scope, now, candidate["id"]),
                    )
                )
            )
            if not sufficient(rows, MIN_SHADOW):
                continue
            result = review(rows)
            record_examples(db, candidate["id"], "review", rows)
            if result["passed"]:
                db.execute(
                    "UPDATE models SET status='retired' WHERE scope=? AND status='incumbent'",
                    (scope,),
                )
            db.execute(
                "UPDATE models SET status=?,review=? WHERE id=?",
                (
                    "incumbent" if result["passed"] else "rejected",
                    encode(result),
                    candidate["id"],
                ),
            )
            actions.append({"id": candidate["id"], "review": result})
        latest = db.execute(
            "SELECT id,born FROM models WHERE scope=? ORDER BY born DESC,rowid DESC LIMIT 1",
            (scope,),
        ).fetchone()
        rows = list(
            distinct_windows(db.execute(query + " ORDER BY issued,seq", (scope, now)))
        )
        # Bound the refit while leaving the full decision and outcome journal intact.
        rows = rows[-4096:]
        if not legacy:
            from .monthly_screen import POLICY

            if (
                len({r["issued"] // DAY for r in rows})
                < POLICY["training"]["min_utc_dates"]
            ):
                continue
        if not sufficient(rows, MIN_FIT):
            continue
        if latest:
            used = {
                r[0]
                for r in db.execute(
                    "SELECT seq FROM model_examples WHERE model=? AND phase='fit'",
                    (latest["id"],),
                )
            }
            # Some long-horizon examples can resolve after newer decisions have been fitted.
            # For pre-manifest models only a strictly later receipt is provably new.
            fresh = sum(
                r["learned_at"] > latest["born"]
                or (
                    bool(used)
                    and r["learned_at"] == latest["born"]
                    and r["seq"] not in used
                )
                for r in rows
            )
            if fresh < MIN_NEW:
                continue
        model = fit(rows)
        if not legacy:
            from .adoption import planning

            model["preregistration"] = planning(rows)
        highwater = rows[-1]["issued"]
        key = hashlib.sha256(
            encode([scope, [r["seq"] for r in rows], model]).encode()
        ).hexdigest()
        db.execute(
            "INSERT INTO models VALUES (?,?,?,?,?,?,NULL)",
            (key, scope, now, highwater, "candidate", encode(model)),
        )
        record_examples(db, key, "fit", rows)
        actions.append({"candidate": key, "fit_windows": len(rows)})
    return actions
