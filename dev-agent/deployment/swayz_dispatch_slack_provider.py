"""Run a reviewed offline test from one scoped Slack approval."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.protected_admission_writer import require_engaged_stop
from agent.slack_provider_dispatch import dispatch_once, find_approval
from agent.slack_provider_status import FAILURES, publish_failure
from agent.one_shot_activation import run_one_supervised_handoff
from agent.slack_offline_permit import assert_slack_armed, issue_offline_permit
from agent.snapshot_reverification import verify_snapshot_before_execution
from swayz_one_shot_window import CONFIG, INBOX, JOBS, JOURNAL, KEY, QUEUE, STOP, admit_held_task, protected_json
from swayz_prepare_reviewed_provider_job import HELD_DB, METADATA_ROOT, SNAPSHOT_ROOT, prepare


POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
CLAIMS = Path("/opt/swayz/activation-stage/slack-provider-claims")
PROVIDER_ROOT = Path("/opt/swayz/provider-only")
PROOF = "swayz-provider-stop-proof.service"
PYTHON = "/usr/bin/python3"
SYSTEMCTL = "/usr/bin/systemctl"
RUNUSER = "/usr/sbin/runuser"


def read_policy():
    if not os.path.lexists(POLICY):
        return None
    policy = protected_json(trusted_root_file(POLICY))
    fields = {"enabled", "approval_db", "control_auth_key", "owner", "channel", "base_sha",
              "grant_script_sha256", "worker_script_sha256", "image_digest", "stop_generation", "armed_at"}
    if not isinstance(policy, dict) or set(policy) != fields or type(policy["enabled"]) is not bool:
        raise PermissionError("Invalid dispatcher policy")
    if not policy["enabled"]:
        return None
    if (any(not isinstance(policy[k], str) for k in fields - {"enabled", "stop_generation", "armed_at"})
            or any(type(policy[k]) is not int or policy[k] < 0 for k in ("stop_generation", "armed_at"))
            or not re.fullmatch(r"[a-f0-9]{40}", policy["base_sha"])
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", policy["image_digest"])):
        raise PermissionError("Invalid dispatcher policy identity")
    return policy


def trusted_root_file(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise PermissionError("Invalid trusted path")
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("Trusted path writable by an unprivileged account")
    return path


def provider_command(args, confirmation, *, timeout):
    # The verified Slack receipt supplies the approval for these fixed legacy
    # entrypoints. No text from the Slack command becomes a shell command.
    result = subprocess.run(
        args, input=confirmation + "\n", text=True, capture_output=True, check=True,
        cwd=PROVIDER_ROOT, timeout=timeout,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "PYTHONPATH": str(PROVIDER_ROOT)},
    )
    output = result.stdout
    return json.loads(output[output.index("{"):])


def run_provider(approval, policy):
    if read_policy() != policy or time.time() > approval.expires_at:
        raise PermissionError("Dispatcher disabled or Slack approval expired")
    job = approval.provider_job
    base_sha = policy["base_sha"]
    grant = trusted_root_file(PROVIDER_ROOT / "deployment/swayz_provider_grant_operator.py")
    worker = trusted_root_file(PROVIDER_ROOT / "deployment/swayz_provider_worker_one_shot.py")
    for path, key in ((grant, "grant_script_sha256"), (worker, "worker_script_sha256")):
        if hashlib.sha256(path.read_bytes()).hexdigest() != policy[key]:
            raise PermissionError("Provider entrypoint does not match the pinned release")
    require_engaged_stop()
    assert_slack_armed(STOP, policy["stop_generation"])
    active = subprocess.run([SYSTEMCTL, "is-active", "--quiet", PROOF], timeout=10, check=False)
    if active.returncode != 3:
        raise PermissionError("Provider proof service must be inactive before dispatch")
    try:
        subprocess.run([SYSTEMCTL, "start", PROOF], timeout=20, check=True)
        if read_policy() != policy or time.time() > approval.expires_at:
            raise PermissionError("Dispatcher disabled or Slack approval expired")
        assert_slack_armed(STOP, policy["stop_generation"])
        identity = ["--job", job, "--base-sha", base_sha]
        issued = provider_command([PYTHON, "-B", str(grant), *identity, "--issue-and-publish"],
                                  "AUTHORISE PROVIDER GRANT " + job, timeout=20)
        if (issued.get("state"), issued.get("job_id"), issued.get("provider_calls")) != ("grant_published", job, 0):
            raise PermissionError("Signed provider grant publication unconfirmed")
        if read_policy() != policy or time.time() > approval.expires_at:
            raise PermissionError("Dispatcher disabled or Slack approval expired before provider calls")
        assert_slack_armed(STOP, policy["stop_generation"])
        return provider_command([RUNUSER, "-u", "swayzdev", "--", PYTHON, "-B",
                                 str(worker), *identity, "--execute-paid"],
                                "AUTHORISE PAID GPT CLAUDE " + job, timeout=150)
    finally:
        subprocess.run([SYSTEMCTL, "stop", PROOF], timeout=20, check=True)


def prepare_snapshot(approval, digest, policy):
    # The held queue belongs to swayzcontrol. Use its existing staging API
    # under that account so SQLite sidecar files keep their normal ownership.
    source = (
        "import sys; from datetime import datetime, timezone; "
        "from agent.held_task_staging import stage_held_task; "
        "stage_held_task(held_db=sys.argv[1], executable_db=sys.argv[2], job_id=sys.argv[3], "
        "task=sys.argv[4], now=datetime.now(timezone.utc))"
    )
    task = f"Run reviewed provider test {approval.provider_job} {digest}"
    subprocess.run(
        [RUNUSER, "-u", "swayzcontrol", "--", PYTHON, "-B", "-c", source,
         str(HELD_DB), QUEUE, approval.slack_job, task],
        cwd=Path(__file__).resolve().parents[1], timeout=20, check=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, capture_output=True,
    )
    return prepare(argparse.Namespace(
        job=approval.slack_job, provider_job=approval.provider_job, base_sha=policy["base_sha"],
        reviewed_digest=digest, image_digest=policy["image_digest"],
    ))


def execute_snapshot(approval, prepared, policy):
    if read_policy() != policy:
        raise PermissionError("Dispatcher policy changed")
    job = approval.slack_job
    metadata_path = METADATA_ROOT / (job + ".metadata.json")
    if prepared["metadata"] != str(metadata_path):
        raise PermissionError("Unexpected protected metadata path")
    metadata = protected_json(metadata_path)
    manifest = prepared["manifest_sha256"]
    snapshot = SNAPSHOT_ROOT / job
    expected = prepared["expected_hashes"]
    if set(expected) != {"tests/test_job_label.py"} or metadata != {
        "job_id": job, "commit_sha": policy["base_sha"], "manifest_sha256": manifest,
        "snapshot": str(snapshot), "snapshot_root": str(SNAPSHOT_ROOT),
        "expected_hashes": expected, "image_digest": policy["image_digest"],
    }:
        raise PermissionError("Offline metadata differs from the reviewed test")
    config = protected_json(CONFIG)
    approved_images = frozenset(config["approved_image_digests"])
    if config["job_db"] != JOBS or config["signing_key_file"] != KEY or policy["image_digest"] not in approved_images:
        raise PermissionError("Executor policy changed")
    verify_snapshot_before_execution(str(snapshot), expected)
    with issue_offline_permit(STOP, job_id=job, manifest=manifest, generation=policy["stop_generation"]):
        admit_held_task(job, scoped_manifest=manifest)
        return run_one_supervised_handoff(
            job_id=job, commit_sha=policy["base_sha"], manifest_sha256=manifest,
            snapshot=str(snapshot), snapshot_root=str(SNAPSHOT_ROOT), expected_hashes=expected,
            image_digest=policy["image_digest"], approved_images=approved_images,
            queue_db=QUEUE, job_db=JOBS, journal_db=JOURNAL, stop_db=STOP,
            signing_key_file=KEY, request_directory=INBOX, scoped=True,
        )


def main():
    if os.geteuid() != 0:
        raise PermissionError("Root-controlled dispatcher required")
    policy = read_policy()
    if policy is None:
        return
    if CLAIMS.resolve() != CLAIMS or not CLAIMS.is_dir() or CLAIMS.stat().st_uid != 0 or CLAIMS.stat().st_mode & 0o077:
        raise PermissionError("Private root-owned claim directory required")
    if policy["image_digest"] not in protected_json(CONFIG)["approved_image_digests"]:
        raise PermissionError("Executor image is not approved")
    key = trusted_root_file(policy["control_auth_key"]).read_bytes()
    if len(key) < 32:
        raise PermissionError("Invalid control key")
    fd = os.open(CLAIMS / ".dispatch.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        approval = find_approval(policy["approval_db"], key=key, owner=policy["owner"],
                                 channel=policy["channel"], claims=CLAIMS, now=int(time.time()),
                                 armed_at=policy["armed_at"])
        if approval is not None:
            result_path = CLAIMS / (approval.slack_job + ".result.json")
            try:
                outcome = dispatch_once(
                    approval, claims=CLAIMS, run_provider=lambda a: run_provider(a, policy),
                    prepare_reviewed=lambda a, digest: prepare_snapshot(a, digest, policy),
                    execute_reviewed=lambda a, prepared: execute_snapshot(a, prepared, policy),
                )
            finally:
                if result_path.is_file():
                    state = protected_json(result_path)["state"]
                    if state in FAILURES:
                        publish_failure(approval.slack_job, state)
            print(json.dumps(outcome, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Legacy subprocess output can include provider details. Log only the error class.
        print("SLACK_PROVIDER_DISPATCH_FAILED", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
