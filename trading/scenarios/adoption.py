"""Seal each calendar month's complete BH family before making any paper model incumbent."""

from collections import defaultdict
from datetime import datetime, timezone
from math import ceil
from statistics import mean, stdev

import numpy as np

from . import monthly_screen as ms
from .forward_ledger import distinct_windows, encode, record_examples, review
import json


def sample_target(sd):
    rule = ms.POLICY["review"]
    return max(
        rule["min_nonoverlap"],
        ceil(((rule["planning_z"] + rule["power_z"]) * sd / rule["effect_bps"]) ** 2),
    )


def planning(rows):
    sd = stdev(r["policy"] - r["control"] for r in rows)
    return {
        "policy_hash": ms.POLICY_HASH,
        "pilot_n": len(rows),
        "pilot_sd_bps": sd,
        "review_n": sample_target(sd),
    }


def bh(values):
    ordered = sorted(values, key=values.get)
    m = len(ordered)
    limit = 1.0
    adjusted = {}
    for i in range(m - 1, -1, -1):
        k = ordered[i]
        limit = min(limit, m * values[k] / (i + 1))
        adjusted[k] = limit
    return adjusted


def payoff_rows(rows):
    for r in rows:
        pred = json.loads(r["prediction"])
        yield (
            ms.week(r["issued"]),
            *(
                r["policy"] if pred[role][0] > 0 else r["control"]
                for role in ("candidate", "incumbent")
            ),
        )


def robustness(rows, rng):
    scored = list(payoff_rows(rows))
    group = defaultdict(list)
    for w, c, _ in scored:
        group[w].append(c)
    candidate = sorted(c for _, c, _ in scored)
    incumbent = sorted(i for _, _, i in scored)
    n = len(rows)
    tail = ceil(ms.POLICY["net"]["worst_tail_fraction"] * n)
    sums = np.array([sum(vals) for vals in group.values()])
    counts = np.array([len(vals) for vals in group.values()])
    ci = ms.interval(sums, counts, rng)
    # Null-centered weekly wild randomization. Entire weeks share each sign.
    signs = rng.choice([-1, 1], size=(20000, len(sums)))
    p = float((1 + np.sum((signs @ sums) >= sums.sum())) / (1 + len(signs)))
    gain = float(sums.sum())
    concentration = float(max(sums) / gain) if gain > 0 else None
    trimmed = mean(
        candidate[: -ceil(ms.POLICY["net"]["max_best_fraction_trimmed"] * n)]
    )
    return dict(
        net_90_bps=ci,
        net_p=p,
        worst_candidate=mean(candidate[:tail]),
        worst_incumbent=mean(incumbent[:tail]),
        trimmed_mean_bps=trimmed,
        largest_week_share=concentration,
        passed=bool(
            ci[0] > 0
            and mean(candidate[:tail]) >= mean(incumbent[:tail])
            and trimmed > 0
            and concentration is not None
            and concentration <= ms.POLICY["net"]["max_week_share"]
        ),
    )


def evaluate(db, scope, cutoff, quarter):
    cand = db.execute(
        "SELECT * FROM models WHERE scope=? AND status='candidate' AND born<?",
        (scope, cutoff),
    ).fetchone()
    if not cand:
        return {"state": "no_candidate", "p": 1.0}
    artifact = json.loads(cand["artifact"])
    plan = artifact.get("preregistration", {})
    if plan.get("policy_hash") != ms.POLICY_HASH:
        return {"state": "different_policy", "p": 1.0}
    if db.execute(
        "SELECT 1 FROM adoption_attempts WHERE scope=? AND quarter=?", (scope, quarter)
    ).fetchone():
        return {"state": "quarter_already_reviewed", "p": 1.0}
    raw = ms.records(db, scope, cand["born"] + 1, cutoff, cand["id"])
    grid = list(distinct_windows(raw))
    rows = [r for r in grid if r["status"] == "complete"]
    rules = ms.POLICY["review"]
    if (
        len(rows) < plan["review_n"]
        or rows[-1]["due"] - rows[0]["issued"] < rules["min_elapsed_days"] * ms.DAY
        or len({ms.week(r["issued"]) for r in rows}) < rules["min_utc_weeks"]
    ):
        return {
            "state": "collecting",
            "p": 1.0,
            "resolved": len(rows),
            "required": plan["review_n"],
        }
    seed = ms.seed(scope, cutoff)
    g = ms.matched(grid, seed, candidate=True)
    robust = robustness(rows, np.random.default_rng(seed))
    prior = review(rows)
    eligible = bool(
        prior["passed"]
        and robust["passed"]
        and g["passed"]
        and g["weeks"] >= rules["min_utc_weeks"]
    )
    return {
        "state": "reviewed",
        "model": cand["id"],
        "preregistration": plan,
        "p": max(g["p"], robust["net_p"]),
        "gates_passed": eligible,
        "gross": g,
        "net": robust,
        "benchmarks": prior,
        "ids": [r["seq"] for r in rows],
    }


def close_month(db, cutoff, now):
    if db.execute("SELECT 1 FROM adoption_months WHERE cutoff=?", (cutoff,)).fetchone():
        return []
    begin = ms.month_start(cutoff - 1)
    day = datetime.fromtimestamp(cutoff - 1, timezone.utc)
    quarter = f"{day.year}-Q{(day.month-1)//3+1}"
    scopes = [
        r[0]
        for r in db.execute(
            "SELECT DISTINCT scope FROM decisions WHERE issued<? ORDER BY scope",
            (cutoff,),
        )
    ]
    reports = {s: evaluate(db, s, cutoff, quarter) for s in scopes}
    qs = bh({s: r["p"] for s, r in reports.items()})
    training = {}
    for s in scopes:
        training[s] = ms.screen(db, s, begin, cutoff)
    fit_q = bh({s: r["p"] for s, r in training.items()})
    actions = []
    for s, r in reports.items():
        r.update(adjusted_p=qs[s], family_count=len(scopes), policy_hash=ms.POLICY_HASH)
        report = training[s]
        report.update(adjusted_p=fit_q[s], family_count=len(scopes))
        report["passed"] = (
            report["passed"] and fit_q[s] <= ms.POLICY["multiplicity"]["fdr"]
        )
        db.execute(
            "UPDATE monthly_screen SET report=? WHERE month=? AND scope=?",
            (encode(report), str(cutoff), s),
        )
        if r["state"] == "reviewed":
            passed = r["gates_passed"] and qs[s] <= ms.POLICY["multiplicity"]["fdr"]
            r.update(
                adopted=passed,
                authority="paper_research_only",
                non_paper_gate="closed_no_verified_cost_route",
            )
            db.execute(
                "INSERT INTO adoption_attempts VALUES (?,?,?,?)",
                (s, quarter, cutoff, r["model"]),
            )
            ids = set(r["ids"]) | set(r["gross"]["used_ids"])
            db.executemany(
                """INSERT INTO burned_windows SELECT scope,seq,issued,due FROM decisions WHERE seq=?""",
                ((i,) for i in sorted(ids)),
            )
            record_examples(db, r["model"], "review", [{"seq": i} for i in r["ids"]])
            # Keep benchmark diagnostics available for every outcome; the
            # top-level pass flag describes the complete monthly adoption decision.
            r.update(r["benchmarks"])
            r["passed"] = passed
            if passed:
                db.execute(
                    "UPDATE models SET status='retired' WHERE scope=? AND status='incumbent'",
                    (s,),
                )
            db.execute(
                "UPDATE models SET status=?, review=? WHERE id=?",
                ("incumbent" if passed else "rejected", encode(r), r["model"]),
            )
            actions.append({"model": r["model"], "adopted": passed})
        db.execute("INSERT INTO adoption_family VALUES (?,?,?)", (cutoff, s, encode(r)))
    db.execute(
        "INSERT INTO adoption_months VALUES (?,?,?,?)",
        (cutoff, now, len(scopes), ms.POLICY_HASH),
    )
    return actions


def scheduled(db, now):
    from .forward_ledger import train

    cutoff = ms.month_start(now)
    # Catch up closed months once. Eligibility and settlement are frozen at each cutoff;
    # models created on a delayed run begin collecting prospective outcomes only now.
    first = db.execute("SELECT min(issued) FROM decisions").fetchone()[0]
    if first is None:
        return []
    end = cutoff
    months = []
    while end > ms.month_start(first):
        months.append(end)
        end = ms.month_start(end - 1)
    actions = []
    for end in reversed(months):
        actions.extend(close_month(db, end, now))
    eligible = {
        s
        for s, in db.execute(
            "SELECT scope FROM monthly_screen WHERE month=? AND json_extract(report,'$.passed')=1",
            (str(cutoff),),
        )
    }
    return actions + train(db, now, eligible=eligible)
