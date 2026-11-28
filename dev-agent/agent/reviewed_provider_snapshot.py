"""Prepare exact provider-reviewed test bytes for the supervised offline executor."""
import hashlib
import json
import os
import re
import stat

from .change_plan import SHA40, SHA64, validate_change_plan
from .development_provider_context import context_digest, encode_development_context, validate_development_proposal
from .providers import anthropic_response, openai_response
from .review_validation import validate_review


PROVIDER_JOB = re.compile(r"swayzprovider[0-9]{8}[a-z][a-z0-9-]{0,24}")
SLACK_JOB = re.compile(r"slack-[a-f0-9]{24}")
CHECKPOINT_LIMIT = 2 * 1024 * 1024 + 1024


def _read_checkpoint(directory_fd, filename, owner_uid, limit):
    # Check the opened file, not a pathname the checkpoint owner can replace.
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or info.st_mode & 0o077 or info.st_size > limit):
            raise PermissionError("Invalid private provider checkpoint")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Provider checkpoint too large")
    return json.loads(data)


def _provider_response(directory_fd, filename, owner_uid):
    record = _read_checkpoint(directory_fd, filename, owner_uid, CHECKPOINT_LIMIT)
    if (not isinstance(record, dict) or set(record) != {"raw_hex", "sha256", "simulated"}
            or record["simulated"] is not False):
        raise PermissionError("A real provider checkpoint is required")
    raw = bytes.fromhex(record["raw_hex"])
    if hashlib.sha256(raw).hexdigest() != record["sha256"]:
        raise PermissionError("Provider checkpoint hash mismatch")
    return raw


def load_reviewed_plan(directory_fd, *, owner_uid, provider_job, base_sha, reviewed_digest,
                       development_context=None):
    """Validate exports as data and require an independently supplied digest."""
    if (not PROVIDER_JOB.fullmatch(provider_job) or not SHA40.fullmatch(base_sha)
            or not SHA64.fullmatch(reviewed_digest)):
        raise ValueError("Invalid provider approval identity")
    proposal = json.loads(openai_response(
        _provider_response(directory_fd, provider_job + ".openai.json", owner_uid)
    ).text)
    if not isinstance(proposal, dict) or set(proposal) != {"base_sha", "branch", "changes", "proposal_sha256"}:
        raise ValueError("Invalid provider proposal schema")
    # Match the provider handoff contract. The model's digest field is ignored.
    canonical = json.dumps(
        {key: value for key, value in proposal.items() if key != "proposal_sha256"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    digest = hashlib.sha256(canonical).hexdigest()
    if digest != reviewed_digest:
        raise PermissionError("Proposal differs from the operator-pinned digest")
    proposal["proposal_sha256"] = digest
    plan = validate_change_plan(
        json.dumps(proposal), approved_base_sha=base_sha, approved_proposal_sha256=digest,
    )
    context_hash = None
    if development_context is not None:
        encoded_context = encode_development_context(development_context)
        validate_development_proposal(plan, encoded_context)
        context_hash = context_digest(encoded_context)
    elif (plan.branch != "agent/job-label-validator-tests" or len(plan.changes) != 1
            or plan.changes[0].path != "tests/test_job_label.py"):
        raise PermissionError("Only the reviewed standalone label-validator test is supported")
    review = validate_review(anthropic_response(
        _provider_response(directory_fd, provider_job + ".claude.json", owner_uid)
    ).text, digest)
    result = _read_checkpoint(directory_fd, provider_job + ".result.json", owner_uid, 32768)
    if (not review.approved or result.get("approved") is not True
            or result.get("state") != "operator_review_required"
            or result.get("job_id") != provider_job
            or result.get("proposal_sha256") != digest
            or result.get("findings") != list(review.findings)
            or result.get("simulated") is not False
            or result.get("execution_authorised") is not False
            or result.get("development_context_sha256") != context_hash):
        raise PermissionError("Provider review and result do not authorise preparation")
    return plan
