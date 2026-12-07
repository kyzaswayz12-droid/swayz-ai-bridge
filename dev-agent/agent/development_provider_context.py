"""Canonical input and file scope for a Slack-approved offline development job."""
import hashlib
import json
from pathlib import PurePosixPath
import re

from .change_plan import BLOCKED, PATH, SHA64
from .collaboration_cost_preview import MAX_TASK_BYTES
from .development_lesson_memory import LESSONS


_FIELDS = {"description", "receipt_sha256", "source_files", "editable_files", "stop_generation"}


class DevelopmentContextTooLarge(ValueError):
    pass


def validate_development_paths(paths):
    for path in paths:
        if not isinstance(path, str) or len(path) > 180 or not PATH.fullmatch(path):
            raise ValueError("Invalid development context path")
        parsed = PurePosixPath(path)
        if (parsed.is_absolute() or str(parsed) != path or parsed.suffix != ".py"
                or ".." in parsed.parts or any(part.startswith(".") for part in parsed.parts)
                or path.startswith(BLOCKED)):
            raise ValueError("Development context requires repository Python paths")


def encode_development_context(context):
    if not isinstance(context, dict) or not _FIELDS <= set(context) or set(context) - (_FIELDS | {"review_checks", "correction"}):
        raise ValueError("Invalid development context schema")
    task = context["description"]
    receipt = context["receipt_sha256"]
    sources = context["source_files"]
    if type(context["stop_generation"]) is not int or context["stop_generation"] < 0:
        raise ValueError("Invalid development stop generation")
    editable = context["editable_files"]
    if (not isinstance(task, str) or not 1 <= len(task) <= 400 or task.strip() != task
            or not isinstance(receipt, str) or not SHA64.fullmatch(receipt)
            or not isinstance(sources, dict) or not 1 <= len(sources) <= 12
            or not isinstance(editable, list) or not 1 <= len(editable) <= 12
            or any(not isinstance(source, str) for source in sources.values())):
        raise ValueError("Invalid development context")
    if "review_checks" in context:
        checks = context["review_checks"]
        if (not isinstance(checks, list) or not 1 <= len(checks) <= len(LESSONS)
                or any(not isinstance(c, str) or c not in LESSONS.values() for c in checks)
                or len(set(checks)) != len(checks)):
            raise ValueError("Invalid advisory review checks")
    if "correction" in context:
        correction = context["correction"]
        fields = {"request_sha256","failed_proposal_sha256","failure_evidence_sha256",
                  "failure_category","failed_files"}
        if (not isinstance(correction,dict) or set(correction)!=fields
                or any(not isinstance(correction[k],str) or not SHA64.fullmatch(correction[k])
                       for k in fields - {"failure_category","failed_files"})
                or correction["failure_category"]!="test_assertion_failure"
                or not isinstance(correction["failed_files"],dict)
                or not 1<=len(correction["failed_files"])<=12
                or any(not isinstance(v,str) for v in correction["failed_files"].values())
                or not set(correction["failed_files"]) <= set(editable)):
            raise ValueError("Invalid corrective context")
        validate_development_paths(correction["failed_files"])
    validate_development_paths(sources)
    validate_development_paths(editable)
    if len(set(editable)) != len(editable):
        raise ValueError("Duplicate editable path")
    encoded = json.dumps({**context, "editable_files": sorted(editable)},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(encoded.encode("ascii")) > MAX_TASK_BYTES:
        raise DevelopmentContextTooLarge("Development context exceeds the provider input allowance")
    return encoded


def context_digest(encoded):
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_development_proposal(plan, encoded_context):
    """Apply the same file scope before review and before snapshot preparation."""
    editable = set(json.loads(encoded_context)["editable_files"])
    if any(change.path not in editable for change in plan.changes):
        raise PermissionError("Proposal changes a file outside the approved scope")
