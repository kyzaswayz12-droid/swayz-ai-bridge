"""Prospective research evidence only. No policy, order or model promotion hooks."""
import hashlib
import json
import math
import sqlite3

ACTIONS = ("enter", "delay")
OUTCOMES = ("win", "loss", "flat", "unpriced")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def setup(db):
    db.execute("PRAGMA recursive_triggers=ON")
    for table in ("intelligence_inputs", "intelligence_outcomes"):
        db.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
            seq INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL,
            payload TEXT NOT NULL, digest TEXT NOT NULL)""")
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_duplicate_guard
            BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE seq=NEW.seq)
            BEGIN SELECT RAISE(ABORT, 'duplicate evidence'); END""")
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{action.lower()}_guard
                BEFORE {action} ON {table} BEGIN
                SELECT RAISE(ABORT, 'append-only evidence'); END""")


def append(db, table, seq, now, payload):
    raw = canonical(payload)
    digest = hashlib.sha256(canonical([seq, now, payload]).encode()).hexdigest()
    db.execute(f"INSERT INTO {table} VALUES(?,?,?,?)", (seq, now, raw, digest))


def capture(db, decision, now):
    """Capture only original decision inputs while the entry is still in the future."""
    issued, entry, due = (decision[k] for k in ("issued", "entry", "due"))
    if not issued <= now < entry < due:
        return False
    seq = decision["seq"]
    if db.execute("SELECT 1 FROM intelligence_inputs WHERE seq=?", (seq,)).fetchone():
        return False
    payload = {k: decision[k] for k in ("sid", "scope", "issued", "entry", "due", "event")}
    for k in ("features", "plan", "prediction"):
        payload[k] = json.loads(decision[k])
    payload.update(candidate=decision["candidate"], incumbent=decision["incumbent"])
    append(db, "intelligence_inputs", seq, now, payload)
    return True


def classify(lesson):
    evidence = lesson.get("evidence", {})
    net = lesson.get("net_bps")
    filled = evidence == {"entry": "filled", "exit": "filled"}
    if not filled or net is None:
        return dict(outcome="unpriced", net_bps=None, execution=evidence,
                    attribution_bps=None, positive_move_net_loss=None)
    if isinstance(net, bool) or not isinstance(net, (float, int)) or not math.isfinite(net):
        raise ValueError("invalid net return")
    attribution = lesson.get("attribution_bps")
    if attribution is not None:
        keys = ("midpoint_move", "spread_cost", "size_cost", "fee_cost")
        if not all(math.isfinite(attribution[k]) for k in keys):
            raise ValueError("invalid attribution")
        reconstructed = attribution[keys[0]] - sum(attribution[k] for k in keys[1:])
        if not math.isclose(reconstructed, net, abs_tol=1e-6, rel_tol=0):
            raise ValueError("attribution does not reconcile")
    return dict(outcome="win" if net > 0 else "loss" if net < 0 else "flat",
                net_bps=net, execution=evidence, attribution_bps=attribution,
                positive_move_net_loss=(attribution["midpoint_move"] > 0 and net < 0
                                        if attribution is not None else None))


def settle(db, seq, now, trial_result, lesson, per_side_fee_bps):
    """Record observation time, never infer the original finalisation timestamp."""
    row = db.execute("SELECT payload FROM intelligence_inputs WHERE seq=?", (seq,)).fetchone()
    if row is None or db.execute("SELECT 1 FROM intelligence_outcomes WHERE seq=?", (seq,)).fetchone():
        return False
    inputs = json.loads(row[0])
    learned = trial_result["learned_at"]
    if not inputs["due"] <= learned <= now:
        raise ValueError("invalid settlement clock")
    if not math.isfinite(per_side_fee_bps) or not 0 <= per_side_fee_bps < 10000:
        raise ValueError("invalid simulated fee")
    actions = {action: classify(lesson[action]) for action in ACTIONS}
    for action, result in actions.items():
        expected = trial_result["net_bps"][action]
        actual = result["net_bps"]
        if (expected is None) != (actual is None) or (actual is not None and
                not math.isclose(expected, actual, abs_tol=1e-6, rel_tol=0)):
            raise ValueError("trial and lesson disagree")
    append(db, "intelligence_outcomes", seq, now, dict(actions=actions,
           trial_learned_at=learned, simulated_per_side_fee_bps=per_side_fee_bps,
           fee_provenance="configured_paper_rate_not_verified_account_tier"))
    return True


def snapshot(db, as_of):
    """As-of eligible pairs, not a claim of independent samples or model readiness."""
    rows = db.execute("""SELECT i.seq,i.observed_at,i.payload,i.digest,
        o.observed_at,o.payload,o.digest FROM intelligence_inputs i
        JOIN intelligence_outcomes o USING(seq)
        WHERE i.observed_at<=? AND o.observed_at<=? ORDER BY i.observed_at,i.seq""",
        (as_of, as_of))
    for seq, captured, raw, ih, settled, outcome, oh in rows:
        inputs, outputs = json.loads(raw), json.loads(outcome)
        for at, data, digest in ((captured, inputs, ih), (settled, outputs, oh)):
            if hashlib.sha256(canonical([seq, at, data]).encode()).hexdigest() != digest:
                raise ValueError("evidence digest mismatch")
        if not inputs["issued"] <= captured < inputs["entry"] < inputs["due"] <= settled:
            raise ValueError("invalid evidence chronology")
        yield dict(seq=seq, captured_at=captured, observed_at=settled, inputs=inputs, outputs=outputs)


def counts(db, as_of):
    """Descriptive counts; separate action populations and missing evidence."""
    result = {a: dict.fromkeys(OUTCOMES, 0) for a in ACTIONS}
    for row in snapshot(db, as_of):
        for action, outcome in row["outputs"]["actions"].items():
            result[action][outcome["outcome"]] += 1
    return result
