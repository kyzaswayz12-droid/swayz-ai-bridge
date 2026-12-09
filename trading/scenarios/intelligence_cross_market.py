"""Fixed cross-market signal challenger; descriptive paper research only."""
from collections import defaultdict
from hashlib import sha256
import math
from .intelligence_evidence import canonical
from . import intelligence_models as baseline

TOPICS = {61: "QQQ.hourly", 66: "ETH-USD.hourly"}


def signal(inputs):
    topic = TOPICS.get(inputs.get("sid"))
    if topic is None:
        return None
    features = inputs.get("features", {})
    plan = inputs.get("plan", {})
    known = plan.get("known_at")
    if type(known) is not int or known > inputs["issued"]:
        return None
    trigger = features.get("trigger")
    if type(trigger) not in (int, float, bool) or trigger not in (0, 1):
        return None
    for key in ("external_move", "btc_move"):
        val = features.get(key)
        if type(val) not in (int, float) or not math.isfinite(val):
            return None
    return topic, str(int(trigger))


def fit(rows, cutoff):
    # Separate source populations even if an upstream scope happens to be shared.
    groups = defaultdict(list)
    for row in rows:
        key = signal(row["inputs"])
        if key is not None:
            groups[key[0]].append(row)
    topics = {}
    for topic, group in sorted(groups.items()):
        base = baseline.fit(group, cutoff)
        if base is None:
            continue
        specialists = {}
        for flag in ("0", "1"):
            subset = [r for r in group if signal(r["inputs"])[1] == flag]
            candidate = baseline.fit(subset, cutoff)
            if candidate is not None:
                specialists[flag] = candidate
        topics[topic] = dict(baseline=base, specialists=specialists)
    artifact = dict(version="external-trigger-v1", cutoff=cutoff, topics=topics,
                    admitted_n=sum(map(len, groups.values())),
                    excluded_n=len(rows)-sum(map(len, groups.values())),
                    promotion_eligible=False)
    artifact["model_id"] = sha256(canonical(artifact).encode()).hexdigest()
    return artifact


def evaluate(model, rows):
    if any(r["inputs"]["issued"] <= model["cutoff"] or
           r["captured_at"] <= model["cutoff"] for r in rows):
        raise ValueError("invalid test chronology")
    groups = defaultdict(list)
    for row in rows:
        key = signal(row["inputs"])
        if key is not None:
            groups[key].append(row)
    comparisons = {}
    for topic, models in model["topics"].items():
        for flag, candidate in models["specialists"].items():
            matched = groups[topic, flag]
            comparisons[topic + ":" + flag] = dict(
                n=len(matched), baseline=baseline.evaluate(models["baseline"], matched),
                challenger=baseline.evaluate(candidate, matched))
    return dict(model_id=model["model_id"], comparisons=comparisons,
                unmatched_n=len(rows)-sum(x["n"] for x in comparisons.values()),
                descriptive_only=True,promotion_eligible=False)
