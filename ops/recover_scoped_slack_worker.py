"""Recover the admitted scoped Slack job after the known pre-Docker mount error."""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile


JOB = "slack-e744b73d1942a1af4a29d911"
RELEASE = "4f01e954c5f8f182af4e98e0e1f4060f3ae7c325"
REPO = "/root/swayz-github-source"
ACTIVATION = Path("/opt/swayz/activation-stage/dev-agent")
EXECUTOR = Path("/opt/swayz/executor-app")
MODULE = "agent/fixed_docker_transport.py"
RESULTS = ACTIVATION.parent / "slack-provider-claims"
UNIT = f"swayz-trusted-executor@{JOB}.service"


def run(*args):
    return subprocess.check_output(args, timeout=45)


def protected(path):
    for part in (path, *path.parents):
        if part.is_symlink() or part.stat().st_uid != 0 or part.stat().st_mode & 0o022:
            raise PermissionError(f"Unprotected deployment path: {part}")


def install_patch(commit):
    target = EXECUTOR / MODULE
    protected(target)
    old = run("git", "-C", REPO, "show", RELEASE + ":dev-agent/" + MODULE)
    new = run("git", "-C", REPO, "show", commit + ":dev-agent/" + MODULE)
    compile(new, str(target), "exec")
    current = target.read_bytes()
    if current == new:
        return
    if current != old:
        raise PermissionError("Installed transport differs from the expected release")
    backup = RESULTS / (JOB + ".original-docker-transport.py")
    with backup.open("xb") as stream:
        stream.write(old)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(new)
            stream.flush()
            os.fchmod(stream.fileno(), target.stat().st_mode & 0o777)
            os.fsync(stream.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


def recover(commit):
    protected(RESULTS)
    protected(ACTIVATION)
    sys.path[:0] = [str(ACTIVATION), str(ACTIVATION / "deployment")]
    from agent.slack_offline_permit import assert_slack_armed, issue_offline_permit
    from agent.slack_provider_dispatch import _publish_once
    from agent.systemd_generated_job_adapter import run_prepared_generated_job
    from swayz_dispatch_slack_provider import read_policy
    from swayz_one_shot_window import INBOX, JOURNAL, KEY, STOP, protected_json

    with (RESULTS / ".dispatch.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        policy = read_policy()
        if policy is None:
            raise PermissionError("Dispatcher policy unavailable")
        generation = policy["stop_generation"]
        assert_slack_armed(STOP, generation)
        claim = protected_json(RESULTS / (JOB + ".claim.json"))
        outcome = protected_json(RESULTS / (JOB + ".result.json"))
        if any(outcome.get(k) != claim.get(k) for k in ("slack_job", "receipt_sha256", "provider_job")):
            raise PermissionError("Saved result does not match the paid claim")
        if (claim.get("slack_job") != JOB or outcome.get("state") != "offline_dispatch_failed"
                or outcome.get("error") != "PermissionError"):
            raise PermissionError("Saved job is not eligible for this recovery")
        log = run("journalctl", "-u", UNIT, "-o", "cat", "--no-pager")
        if b"PermissionError: Read-only workspace required" not in log:
            raise PermissionError("The original pre-Docker transport error was not found")
        meta_path = ACTIVATION.parent / "reviewed-provider-metadata" / (JOB + ".metadata.json")
        if outcome.get("metadata") != str(meta_path):
            raise PermissionError("Saved metadata identity mismatch")
        meta = protected_json(meta_path)
        request = protected_json(Path(INBOX) / (JOB + ".json"), max_bytes=131072)
        manifest = meta["manifest_sha256"]
        expected = meta["expected_hashes"]
        calculated = hashlib.sha256(json.dumps({
            "provider_job": claim["provider_job"], "proposal_sha256": outcome["proposal_sha256"],
            "expected_hashes": expected,
        }, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
        snapshot_root = "/opt/swayz/approved-snapshots"
        snapshot = snapshot_root + "/" + JOB
        if (meta["job_id"] != JOB or request["job_id"] != JOB or request.get("scoped") is not True
                or request["provider"] != "none" or request["request_id"] is not None
                or manifest != calculated or request["expected_manifest"] != manifest
                or meta["commit_sha"] != policy["base_sha"] or request["expected_commit_sha"] != meta["commit_sha"]
                or set(expected) != {"tests/test_job_label.py"} or request["expected_hashes"] != expected
                or meta["image_digest"] != policy["image_digest"] or request["image_digest"] != meta["image_digest"]
                or any(record["snapshot"] != snapshot or record["snapshot_root"] != snapshot_root
                       for record in (meta, request))):
            raise PermissionError("Signed request does not match the saved reviewed manifest")
        with closing(sqlite3.connect(Path(JOURNAL).as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT state,exit_code,result_excerpt FROM worker_jobs WHERE job_id=?",
                             (JOB,)).fetchone()
        if row != ("admitted", None, ""):
            raise PermissionError("Original job already entered execution or is unavailable")
        install_patch(commit)
        _publish_once(RESULTS, JOB + ".offline-recovery.json", {"job": JOB, "manifest": manifest})
        with issue_offline_permit(STOP, job_id=JOB, manifest=manifest, generation=generation):
            result = run_prepared_generated_job(
                job_id=JOB, snapshot=snapshot, snapshot_root=snapshot_root,
                expected_hashes=expected, signing_key_path=KEY,
                require_running=lambda: assert_slack_armed(STOP, generation))
        if result != {"state": "passed", "cleanup_verified": True}:
            raise RuntimeError("Offline recovery did not finish with verified cleanup")
        print(f"SLACK_OFFLINE_RECOVERED {JOB} state=passed cleanup=verified provider_calls=0")


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise PermissionError("Run on the worker as root")
    os.umask(0o077)
    recover(sys.argv[1])
