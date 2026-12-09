"""Research-only economic labels and chronological evaluation samples.

Configured simulated fees are not verified account entitlements. No order or
promotion hooks; missing execution evidence is never converted to zero P&L.
"""
import math
from collections import defaultdict
from .intelligence_evidence import snapshot
from .economic_shadow import repriced_net


def economic_label(action, fee):
    net = action["net_bps"]
    attribution = action["attribution_bps"]
    label = dict(outcome=action["outcome"], net_bps=net,
                 executable=None if net is None else True,
                 execution=action["execution"], gross_bps=None,
                 breakeven_equal_side_fee_bps=None, costs=None)
    if net is None:
        statuses = set(action["execution"].values())
        if "insufficient_depth" in statuses:
            label["executable"] = False
        return label
    if attribution is None:
        return label
    gross = net + attribution["fee_cost"]
    if not math.isclose(repriced_net(gross, fee, fee), net,
                        abs_tol=1e-6, rel_tol=0):
        raise ValueError("fee arithmetic does not reconcile")
    # Solve (1+gross/10000)*(1-f)/(1+f)=1.
    threshold = gross / (2 + gross / 10000) if gross >= 0 else None
    label.update(gross_bps=gross, breakeven_equal_side_fee_bps=threshold,
                 costs={key: attribution[key] for key in
                        ("spread_cost", "size_cost", "fee_cost")})
    return label


def rows(db, as_of):
    """Keep immutable features and labels separate; no hypothetical repricing."""
    for row in snapshot(db, as_of):
        fee = row["outputs"]["simulated_per_side_fee_bps"]
        yield dict(seq=row["seq"], captured_at=row["captured_at"],
                   observed_at=row["observed_at"], inputs=row["inputs"],
                   fee_bps=fee, fee_provenance=row["outputs"]["fee_provenance"],
                   labels={k: economic_label(v, fee) for k, v in
                           row["outputs"]["actions"].items()})


def chronological_split(db, cutoff, as_of, embargo_seconds=0):
    """Per-scope non-overlapping windows, with labels available before fit.

    Test inputs must be captured strictly after cutoff plus embargo. This
    does not establish independence between different scopes or assets.
    """
    if embargo_seconds < 0 or cutoff >= as_of:
        raise ValueError("invalid split")
    groups = defaultdict(list)
    for row in rows(db, as_of):
        groups[row["inputs"]["scope"]].append(row)
    result = {}
    for scope, candidates in groups.items():
        train, test = [], []
        ends = {"train": -1, "test": cutoff + embargo_seconds}
        for row in sorted(candidates, key=lambda r: (r["inputs"]["issued"], r["seq"])):
            start, end = row["inputs"]["issued"], row["inputs"]["due"]
            if row["observed_at"] <= cutoff and end <= cutoff:
                target, name = train, "train"
            elif start > cutoff + embargo_seconds and row["captured_at"] > cutoff + embargo_seconds:
                target, name = test, "test"
            else:
                continue
            if start < ends[name]:
                continue
            target.append(row)
            ends[name] = end
        result[scope] = dict(train=train, test=test)
    return result
