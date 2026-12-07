"""Prepare a reviewed test for a held Slack job. Does not admit or execute it."""
import argparse
from difflib import unified_diff
import hashlib
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.development_provider_context import (
    context_digest, encode_development_context, validate_development_paths,
)
from agent.reviewed_provider_snapshot import SLACK_JOB, load_reviewed_plan
from agent.slack_provider_status import MAX_PATCH_BYTES, publish_review_patch
from agent.slack_provider_dispatch import _publish_once
from agent.snapshot_reverification import verify_snapshot_before_execution
from agent.worker_snapshot import prepare_readonly_snapshot
from deployment.swayz_one_shot_window import CONFIG, protected_json


RESULTS = Path("/home/swayzdev/swayz-agent/data/provider-results")
HELD_DB = Path("/var/lib/swayzcontrol/held/tasks.db")
SNAPSHOT_ROOT = Path("/opt/swayz/approved-snapshots")
METADATA_ROOT = Path("/opt/swayz/activation-stage/reviewed-provider-metadata")


def reviewed_patch(baseline, changes):
    def lines(content):
        parts = content.split("\n")
        return [line + "\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])

    patch = []
    for path, new in sorted(changes.items()):
        old = baseline.get(path)
        if old == new:
            continue
        if old is None:
            patch.extend((f"diff --git a/{path} b/{path}\n", "new file mode 100644\n"))
        diff = unified_diff(lines(old.decode("utf-8")) if old is not None else [],
                            lines(new.decode("utf-8")),
                            fromfile=f"a/{path}" if old is not None else "/dev/null",
                            tofile=f"b/{path}")
        for line in diff:
            patch.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    result = "".join(patch)
    if not 0 < len(result.encode("utf-8")) <= MAX_PATCH_BYTES:
        raise ValueError("Review patch is empty or exceeds the Slack delivery limit")
    return result


def open_checkpoint_dir(path, owner_uid):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != owner_uid or info.st_mode & 0o077:
            raise PermissionError("Private provider result directory required")
        return os.dup(fd)
    finally:
        os.close(fd)


def prepare(args, *, development_context=None, baseline_files=None):
    if os.geteuid() != 0 or not SLACK_JOB.fullmatch(args.job):
        raise PermissionError("Root operator and held Slack job required")
    task = f"Run reviewed provider test {args.provider_job} {args.reviewed_digest}"
    db = sqlite3.connect(HELD_DB.as_uri() + "?mode=ro", uri=True)
    try:
        row = db.execute("SELECT task,state FROM held_tasks WHERE job_id=?", (args.job,)).fetchone()
    finally:
        db.close()
    if row is None or row[1] != "held" or row[0].split("\n", 1)[0].strip() != task:
        raise PermissionError("Held task does not name this provider job and digest")

    uid = pwd.getpwnam("swayzdev").pw_uid
    provider_fd = open_checkpoint_dir(RESULTS, uid)
    try:
        plan = load_reviewed_plan(provider_fd, owner_uid=uid, provider_job=args.provider_job,
                                  base_sha=args.base_sha, reviewed_digest=args.reviewed_digest,
                                  development_context=development_context)
    finally:
        os.close(provider_fd)

    images = protected_json(str(CONFIG))["approved_image_digests"]
    if args.image_digest not in images:
        raise PermissionError("Executor image is not approved")
    for root in (SNAPSHOT_ROOT, METADATA_ROOT):
        if root.resolve() != root or not root.is_dir():
            raise PermissionError("Invalid executor preparation directory")
        info = root.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("Executor preparation directory must be root-controlled")

    snapshot = SNAPSHOT_ROOT / args.job
    metadata = METADATA_ROOT / (args.job + ".metadata.json")
    if os.path.lexists(snapshot) or os.path.lexists(metadata):
        raise FileExistsError("Job artefacts already exist")
    manifest = {"provider_job": args.provider_job, "proposal_sha256": plan.proposal_sha256}
    changes = {change.path: change.content.encode("utf-8") for change in plan.changes}
    if development_context is None:
        if baseline_files is not None:
            raise PermissionError("Baseline files require approved development context")
        approved_files = {}
    else:
        encoded = encode_development_context(development_context)
        if not isinstance(baseline_files, dict) or any(
                not isinstance(content, bytes) for content in baseline_files.values()):
            raise PermissionError("Pinned baseline files are required")
        validate_development_paths(baseline_files)
        if any(baseline_files.get(path) != content.encode("utf-8")
               for path, content in development_context["source_files"].items()):
            raise PermissionError("Provider context differs from the pinned baseline")
        approved_files = dict(baseline_files)
        manifest["development_context_sha256"] = context_digest(encoded)
        patch = reviewed_patch(baseline_files, changes)
        manifest["patch_sha256"] = hashlib.sha256(patch.encode("utf-8")).hexdigest()
    approved_files.update(changes)
    expected = {path: hashlib.sha256(content).hexdigest() for path, content in approved_files.items()}
    manifest["expected_hashes"] = expected
    manifest_sha = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()
    with tempfile.TemporaryDirectory(prefix=".reviewed-provider-", dir=SNAPSHOT_ROOT) as temporary:
        source = Path(temporary)
        for path, code in approved_files.items():
            target = source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(code)
        prepare_readonly_snapshot(str(source), str(snapshot), expected_files=expected)
    verify_snapshot_before_execution(str(snapshot), expected)
    if development_context is not None:
        publish_review_patch(args.job, plan.base_sha, patch)

    data = {"job_id": args.job, "commit_sha": plan.base_sha, "manifest_sha256": manifest_sha,
            "snapshot": str(snapshot), "snapshot_root": str(SNAPSHOT_ROOT),
            "expected_hashes": expected, "image_digest": args.image_digest}
    # Publish a complete protected input or leave no metadata to authorise.
    fd, pending = tempfile.mkstemp(prefix=".reviewed-provider-", dir=METADATA_ROOT)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(pending, metadata)
    finally:
        os.unlink(pending)
    # Retain the exact reviewed manifest alongside the protected executor
    # metadata. A later failure must not depend on reconstructing it from
    # mutable provider checkpoints.
    _publish_once(METADATA_ROOT, args.job + ".manifest.json", manifest, mode=0o600)
    if development_context is not None:
        proposal = {"base_sha":plan.base_sha,"branch":plan.branch,
                    "changes":[{"path":c.path,"content":c.content} for c in plan.changes],
                    "proposal_sha256":plan.proposal_sha256}
        _publish_once(METADATA_ROOT, args.job + ".context.json",
                      json.loads(encode_development_context(development_context)), mode=0o600)
        _publish_once(METADATA_ROOT, args.job + ".proposal.json",proposal,mode=0o600)
    return {"state": "awaiting_operator_approval", "metadata": str(metadata),
            "job_id": args.job, "base_sha": plan.base_sha, "image_digest": args.image_digest,
            "manifest_sha256": manifest_sha, **manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("job", "provider-job", "base-sha", "reviewed-digest", "image-digest"):
        parser.add_argument("--" + flag, required=True)
    print(json.dumps(prepare(parser.parse_args()), sort_keys=True))


if __name__ == "__main__":
    main()
