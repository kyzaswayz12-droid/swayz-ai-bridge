"""Fixed regime-conditioned research challenger with matched baseline scoring."""
from collections import defaultdict
from hashlib import sha256
from .intelligence_evidence import canonical
from . import intelligence_models as baseline
from . import intelligence_cross_market as cross_market
from . import intelligence_ml as ml
from . import intelligence_forest as forest
from . import intelligence_boosting as boosting
from . import intelligence_reliability as reliability
from . import intelligence_decision as decision


def regime(inputs):
    # Original registered trend/volatility flags, not reconstructed future bars.
    value = inputs.get("plan", {}).get("match_regime")
    if not isinstance(value, (list, tuple)) or len(value) != 2 or any(
            type(x) not in (bool, int) or x not in (0, 1) for x in value):
        return None
    return str(int(value[0])) + ":" + str(int(value[1]))


def fit(rows, cutoff):
    base = baseline.fit(rows, cutoff)
    if base is None:
        return None
    groups = defaultdict(list)
    for row in rows:
        key = regime(row["inputs"])
        if key is not None:
            groups[key].append(row)
    specialists = {}
    for key, group in sorted(groups.items()):
        model = baseline.fit(group, cutoff)
        if model is not None:
            specialists[key] = model
    linear = ml.fit(rows, cutoff)
    trees = forest.fit(rows, cutoff, linear)
    artifact = dict(version="registered-regime-v1", cutoff=cutoff,
                    scope=base["scope"], baseline=base, specialists=specialists,
                    unknown_regime_n=sum(regime(r["inputs"]) is None for r in rows),
                    promotion_eligible=False, cross_market=cross_market.fit(rows, cutoff), ml=linear, forest=trees, boosting=boosting.fit(rows, cutoff, trees))
    artifact["model_id"] = sha256(canonical(artifact).encode()).hexdigest()
    return artifact


def evaluate(model, rows):
    # Compare each specialist with the unconditional baseline on identical rows.
    overall = baseline.evaluate(model["baseline"], rows)
    groups = defaultdict(list)
    for row in rows:
        groups[regime(row["inputs"])].append(row)
    comparisons = {}
    for key, specialist in model["specialists"].items():
        matched = groups[key]
        a = baseline.evaluate(model["baseline"], matched)
        b = baseline.evaluate(specialist, matched)
        comparisons[key] = dict(n=len(matched), baseline=a, challenger=b)
    result = dict(model_id=model["model_id"], baseline=overall,
                comparisons=comparisons,
                unmatched_n=len(rows)-sum(x["n"] for x in comparisons.values()),
                descriptive_only=True,promotion_eligible=False)
    if "cross_market" in model:
        result["cross_market"] = cross_market.evaluate(model["cross_market"], rows)
    if model.get("ml") is not None:
        result["ml"] = ml.evaluate(model["ml"], rows)
    if model.get("forest") is not None:
        result["forest"] = forest.evaluate(model["forest"], rows)
    if model.get("boosting") is not None:
        result["boosting"] = boosting.evaluate(model["boosting"], rows)
    result["reliability"] = reliability.review(model, rows)
    if model.get("boosting") is not None:
        result["shadow_decisions"] = decision.evaluate(model["boosting"], rows)
    return result
