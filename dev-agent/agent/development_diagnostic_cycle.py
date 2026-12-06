"""Offline diagnostic integration, not an approval or execution path.

The caller supplies a repository scope already verified by the operator.
The journal is opened read-only. Diagnostic hints are not evidence of a
verified fix and never enter a provider request through this module.
"""
from contextlib import closing
from pathlib import Path
import sqlite3

from .development_failure_evidence import read_evidence
from .development_lesson_memory import (
    COMMIT, HEX, LESSONS, DevelopmentLessonMemory, Observation,
)

REVIEW_CHECKS = {
    "check_assertion_and_interacting_conditions": (
        "Trace all applicable validation conditions using the exact test inputs.",
        "Confirm the intended condition, not an earlier guard, determines the result.",
    ),
    "inspect_fixture_and_exception": (
        "Check fixture construction and the exact exception contract.",
    ),
    "inspect_pinned_dependencies": (
        "Check imports and dependencies against the pinned repository and test image.",
    ),
    "inspect_test_expectations": (
        "Compare test expectations with the implementation and requested behavior.",
    ),
}


def observe_job(journal, memory, *, job_id, base_sha, scope_sha256):
    """Record only possible failure observations; do not approve a correction."""
    if not isinstance(base_sha, str) or not COMMIT.fullmatch(base_sha):
        raise ValueError("Pinned base revision required")
    if not isinstance(scope_sha256, str) or not HEX.fullmatch(scope_sha256):
        raise ValueError("Pinned scope digest required")
    source, destination = Path(journal).resolve(strict=True), Path(memory).resolve()
    if source == destination or (destination.exists() and source.samefile(destination)):
        raise PermissionError("Journal and observation storage must differ")
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        evidence = read_evidence(db, job_id)
    category = evidence["category"]
    if evidence.get("state") != "failed" or category not in LESSONS:
        return {"job_id":job_id,"category":category,"observation_added":False,
                "review_checks":[],"diagnostic_only":True,"execution_authorised":False}
    store = DevelopmentLessonMemory(destination)
    try:
        added = store.remember(Observation(job_id,evidence["evidence_sha256"],
                                          base_sha,scope_sha256,category))
        hints = store.hints(base_sha=base_sha,scope_sha256=scope_sha256)
    finally:
        store.close()
    checks = [{"check":h["review_check"],"observations":h["observations"],
               "guidance":list(REVIEW_CHECKS[h["review_check"]])} for h in hints]
    return {"job_id":job_id,"category":category,"evidence_sha256":evidence["evidence_sha256"],
            "observation_added":added,"review_checks":checks,
            "scope_provenance":"caller_supplied_not_authenticated",
            "verified_fix":False,"diagnostic_only":True,
            "execution_authorised":False,"provider_calls":0}
