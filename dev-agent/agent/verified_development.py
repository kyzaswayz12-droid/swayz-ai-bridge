"""Look up reviewed, offline-tested development work within the same scope."""
from collections import Counter
import hashlib
import json

from .slack_provider_dispatch import SLACK_JOB


def _sha256(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def solution_scope(policy):
    profile = policy["development"]
    identity = {
        key: sorted(value) if isinstance(value, list) else value
        for key, value in profile.items()
    }
    identity["image_digest"] = policy["image_digest"]
    return _sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")))


def _verified(outcome):
    return (outcome.get("state") == "passed"
            and outcome.get("cleanup_verified") is True
            and isinstance(outcome.get("verified_patch_sha256"), str))


def find_verified_solution(outcomes, *, scope, task, base_sha, read_patch):
    task_digest = _sha256(task)
    for outcome in outcomes:
        job = outcome.get("slack_job")
        if (outcome.get("solution_scope") != scope or outcome.get("task_sha256") != task_digest
                or not _verified(outcome) or not isinstance(job, str) or not SLACK_JOB.fullmatch(job)):
            continue
        artifact = read_patch(job)
        if (artifact and artifact["base_sha"] == base_sha
                and _sha256(artifact["patch"]) == outcome["verified_patch_sha256"]):
            return {
                "state": "verified_reference", "original_job": job, "base_sha": base_sha,
                "patch": artifact["patch"], "provider_calls": 0,
            }
    return {"state": "no_verified_reference", "provider_calls": 0}


def development_statistics(outcomes, scope):
    by_state = Counter()
    verified = known_calls = unknown = 0
    for outcome in outcomes:
        if outcome.get("solution_scope") != scope:
            continue
        by_state[outcome["state"]] += 1
        verified += _verified(outcome)
        calls = outcome.get("provider_calls")
        if type(calls) is int:
            known_calls += calls
        else:
            unknown += 1
    return {"by_state": dict(by_state), "verified_references": verified,
            "confirmed_provider_calls": known_calls, "outcomes_with_unknown_provider_calls": unknown}
