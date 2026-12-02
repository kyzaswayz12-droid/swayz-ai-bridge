"""Preregistered gross matched-entry screen and calendar-week inference."""

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from .forward_ledger import encode

POLICY_BYTES = Path(__file__).with_name("promotion_policy.json").read_bytes()
POLICY = json.loads(POLICY_BYTES)
POLICY_HASH = sha256(POLICY_BYTES).hexdigest()
DAY = 86400
WEEK = 7 * DAY


def week(at):
    return (at + 3 * DAY) // WEEK  # Weeks begin Monday, 00:00 UTC.


def month_start(at):
    return int(
        datetime.fromtimestamp(at, timezone.utc)
        .replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )


def interval(sums, counts, rng):
    sums, counts = np.asarray(sums), np.asarray(counts)
    draws = rng.integers(
        0, len(sums), size=(POLICY["gross"]["bootstrap_week_draws"], len(sums))
    )
    sample = sums[draws].sum(axis=1) / counts[draws].sum(axis=1)
    alpha = (1 - POLICY["gross"]["central_interval"]) / 2
    return np.quantile(sample, [alpha, 1 - alpha]).tolist()


def prepare_regime(db, now):
    closed = now // 3600 * 3600
    if db.execute("SELECT 1 FROM match_regimes WHERE at=?", (closed,)).fetchone():
        return
    # Seven-day trend and trailing 24h volatility against a strictly earlier reference.
    rows = db.execute(
        """SELECT at,received,data FROM bars WHERE topic='btc.hourly' AND
        at BETWEEN ? AND ? AND received<=? ORDER BY at""",
        (closed - 168 * 3600, closed, now),
    ).fetchall()
    if len(rows) != 169:
        return
    prices = np.array([json.loads(r["data"])["close"] for r in rows])
    returns = np.diff(np.log(prices))
    historical = [
        np.linalg.norm(returns[i : i + 24]) for i in range(0, len(returns) - 24, 24)
    ]
    db.execute(
        "INSERT INTO match_regimes VALUES (?,?,?,?)",
        (
            closed,
            max(r["received"] for r in rows),
            int(prices[-1] > prices[0]),
            int(np.linalg.norm(returns[-24:]) >= np.median(historical)),
        ),
    )


def gross_legs(row):
    if row["status"] != "complete":
        return None
    d = json.loads(row["detail"])
    if "gross_policy" in d and "gross_control" in d:
        return d["gross_policy"], d["gross_control"]
    if isinstance(d.get("policy"), dict) and isinstance(d.get("comparator"), dict):
        return d["policy"]["gross_bps"], d["comparator"]["gross_bps"]
    return None


def matching_groups(rows, *, candidate=False):
    groups = defaultdict(list)
    missing = set()
    end = 0
    for r in rows:
        if r["issued"] < end:
            continue
        plan = json.loads(r["plan"])
        regime = plan.get("match_regime")
        if regime is None:
            continue
        arm = plan.get("arm")
        if arm is None:
            f = json.loads(r["features"])
            trigger = plan.get(
                "registered_trigger", f.get("registered_signal", f.get("trigger"))
            )
            if trigger in (0, 1):
                arm = "signal" if trigger else "control"
        if arm not in ("signal", "control"):
            continue
        end = r["due"]
        block = r["issued"] // (14 * DAY)
        legs = gross_legs(r)
        if legs is None:
            missing.add(block)
            continue
        key = (
            block,
            *regime,
            datetime.fromtimestamp(r["issued"], timezone.utc).weekday() >= 5,
            r["due"] - r["entry"],
        )
        # Compare the gross payoff of the same policy leg at randomly matched entries.
        # For a fitted model, make its recorded choice on signal AND placebo opportunities.
        arm_idx = 0
        if candidate:
            arm_idx = int(json.loads(r["prediction"])["candidate"][0] <= 0)
        groups[key].append((r["seq"], week(r["issued"]), legs[arm_idx], arm))
    return groups, missing


def block_impact(groups, missing):
    excluded = retained = 0
    for key, group in groups.items():
        signals = sum(row[3] == "signal" for row in group)
        if len(group) - signals >= signals:
            if key[0] in missing:
                excluded += signals
            else:
                retained += signals
    return dict(excluded=excluded, retained=retained, flagged_blocks=len(missing))


def matched(rows, seed, *, candidate=False):
    rng = np.random.default_rng(seed)
    groups, missing = matching_groups(rows, candidate=candidate)
    impact = block_impact(groups, missing)
    contributions = []
    days = set()
    actual = 0.0
    draws = POLICY["gross"]["random_schedules"]
    null = np.zeros(draws)
    membership = []
    burn = []
    for key, group in sorted(groups.items()):
        if key[0] in missing:
            continue
        sig = [r for r in group if r[3] == "signal"]
        ctrl = [r for r in group if r[3] == "control"]
        if not sig or len(ctrl) < len(sig):
            continue
        scores = np.array([r[2] for r in ctrl])
        # Each draw is without replacement within its stratum. All available windows
        # were de-overlapped before looking at returns or drawing any placebo.
        weekly = defaultdict(lambda: [0.0, 0, 0.0, 0])
        for _, w, value, _ in sig:
            weekly[w][0] += value
            weekly[w][1] += 1
            actual += value
        for _, w, value, _ in ctrl:
            weekly[w][2] += value
            weekly[w][3] += 1
        contributions.append(weekly)
        days.update(weekly)
        null += np.array(
            [
                scores[rng.choice(len(ctrl), size=len(sig), replace=False)].sum()
                for _ in range(draws)
            ]
        )
        membership.extend(r[0] for r in sig)
        burn.extend(r[0] for r in group)
    if len(days) < 2:
        return {
            "passed": False,
            "p": 1.0,
            "weeks": len(days),
            "block_impact": impact,
            "signal_ids": membership,
            "used_ids": burn,
        }
    # Resample both arms together, preserving their within-week dependence.
    # A bootstrap sample with no controls for a represented signal stratum
    # cannot support superiority; retain it as an unbounded lower replicate.
    weeks = sorted(days)
    draws_n = POLICY["gross"]["bootstrap_week_draws"]
    weights = rng.multinomial(len(weeks), [1 / len(weeks)] * len(weeks), size=draws_n)
    excess = np.zeros(draws_n)
    count = np.zeros(draws_n)
    valid = np.ones(draws_n, dtype=bool)
    total = 0.0
    for item in contributions:
        array = np.array([item.get(w, (0.0, 0.0, 0.0, 0.0)) for w in weeks])
        a, n, b, m = (weights @ array).T
        valid &= (n == 0) | (m > 0)
        excess += a - n * np.divide(b, m, out=np.zeros_like(b), where=m > 0)
        count += n
        x, n0, y, m0 = array.sum(axis=0)
        total += x - n0 * y / m0
    valid &= count > 0
    sampled = np.full(draws_n, -np.inf)
    sampled[valid] = excess[valid] / count[valid]
    alpha = (1 - POLICY["gross"]["central_interval"]) / 2
    endpoints = np.quantile(sampled, [alpha, 1 - alpha], method="inverted_cdf")
    ci = [float(x) if np.isfinite(x) else None for x in endpoints]
    return {
        "passed": ci[0] is not None and ci[0] > 0,
        "weeks": len(days),
        "gross_90_bps": ci,
        "gross_excess_bps": total / len(membership),
        "p": float((1 + np.sum(null >= actual)) / (draws + 1)),
        "signal_ids": membership,
        "block_impact": impact,
        "used_ids": burn,
    }


def records(db, scope, begin, cutoff, candidate=None):
    extra = ""
    args = [cutoff, scope, begin, cutoff]
    if candidate:
        extra = """ AND d.candidate=? AND NOT EXISTS (SELECT 1 FROM burned_windows b
              WHERE b.scope=d.scope AND b.entry_at<d.due AND b.exit_at>d.issued)"""
        args.append(candidate)
    return list(
        db.execute(
            """SELECT d.*,o.status,o.detail,o.control,o.policy,o.learned_at FROM decisions d
        LEFT JOIN outcomes o ON o.seq=d.seq AND o.learned_at<? WHERE d.scope=? AND d.issued>=?
        AND d.due<?"""
            + extra
            + " ORDER BY d.issued,d.seq",
            args,
        )
    )


def seed(scope, cutoff):
    return int.from_bytes(
        sha256(encode([POLICY_HASH, scope, cutoff]).encode()).digest()[:8], "big"
    )


def screen(db, scope, begin, cutoff):
    rows = records(db, scope, begin, cutoff)
    report = matched(rows, seed(scope, cutoff))
    db.execute(
        "INSERT INTO monthly_screen VALUES (?,?,?)",
        (str(cutoff), scope, encode(report)),
    )
    return report
