"""Recommend a development route and compare it with recorded outcomes."""
from collections import Counter, defaultdict
import re

_DOCSTRING_TASK = re.compile(r"add a module docstring to ([\w./-]+\.py): ([^\r\n]+)", re.ASCII | re.IGNORECASE)
ROUTES = frozenset({"local_skill", "verified_reference", "provider"})


def recommend_route(task, *, pinned_paths, editable_paths, find_reference):
    """Use positive matches only. Recommendations grant no execution authority."""
    match = _DOCSTRING_TASK.fullmatch(task)
    if match and match[1] in pinned_paths and match[1] in editable_paths and match[2].strip():
        return "local_skill"
    if find_reference()["state"] == "verified_reference":
        return "verified_reference"
    return "provider"


def routing_statistics(outcomes, scope):
    groups = defaultdict(Counter)
    skipped = 0
    for outcome in outcomes:
        if outcome.get("solution_scope") != scope:
            continue
        recommendation = outcome.get("routing_recommendation")
        if recommendation not in ROUTES:
            skipped += 1
            continue
        group = groups[recommendation]
        group["jobs"] += 1
        if outcome["state"] == "passed" and outcome.get("cleanup_verified") is True:
            group["verified_passes"] += 1
        calls = outcome.get("provider_calls")
        if type(calls) is int:
            group["confirmed_provider_calls"] += calls
        else:
            group["unknown_provider_call_counts"] += 1
    return {
        "mode": "shadow",
        "by_recommendation": {route: dict(counts) for route, counts in sorted(groups.items())},
        "jobs_without_recommendations": skipped,
    }
