"""Install and arm the PR #28 worker release on the existing Swayz worker."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time


RELEASE = "4f01e954c5f8f182af4e98e0e1f4060f3ae7c325"
BASE_SHA = "bfa18ec2b266d8a7c528d62fddb9a9002c527e40"
IMAGE = "sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30"
OWNER = "U0C8E2C78CQ"
CHANNEL = "C0C7PBGNBLL"
CONTROL = "swayz-worker-control.service"
TIMER = "swayz-slack-provider-dispatch.timer"
DISPATCH = "swayz-slack-provider-dispatch.service"
PROOF = "swayz-provider-stop-proof.service"
REPO = Path("/root/swayz-github-source")
CONTROL_APP = Path("/opt/swayz/control-app")
EXECUTOR = Path("/opt/swayz/executor-app")
ACTIVATION = Path("/opt/swayz/activation-stage/dev-agent")
PROVIDER = Path("/opt/swayz/provider-only/deployment")
SYSTEMD = Path("/etc/systemd/system")
STATE = Path("/var/lib/swayzcontrol/state")
STOP = STATE / "stop.db"
APPROVALS = STATE / "slack-approvals.db"
POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
DISPATCH_KEY = POLICY.with_name("slack-provider-control-auth.key")
EXISTING_CONTROL_KEY = STATE.parent / "control-auth.key"
DROPIN = SYSTEMD / (CONTROL + ".d") / "90-scoped-slack-approval.conf"
PYTHON = "/opt/swayz/control-venv/bin/python"
SHARED = ("control_authentication", "slack_approval", "slack_provider_dispatch")
CONTROLS = SHARED + ("emergency_stop", "slack_provider_status",
                     "worker_control_server", "worker_control_service")
WORKER = SHARED + ("fixed_docker_transport", "local_supervised_worker_service",
                   "persistent_stop_guard", "slack_offline_permit",
                   "trusted_docker_executor", "trusted_executor_entrypoint")
HANDOFF = SHARED + ("development_task_intake", "emergency_stop", "one_shot_activation",
                    "operator_held_promotion", "operator_signed_request",
                    "persistent_stop_guard", "reviewed_provider_snapshot", "restricted_dispatch",
                    "slack_offline_permit", "slack_provider_status")


def run(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, timeout=45, check=True, stdout=subprocess.PIPE).stdout


def property_value(unit, name):
    return run("systemctl", "show", unit, "-p", name, "--value").decode().strip()


def require_inactive(unit):
    if property_value(unit, "ActiveState") != "inactive":
        raise RuntimeError(f"{unit} must be inactive")


def root_path(path):
    if path.resolve() != path:
        raise PermissionError(f"Unexpected symlink in {path}")
    for part in (path, *path.parents):
        s = part.stat()
        if s.st_uid != 0 or s.st_mode & 0o022:
            raise PermissionError(f"{part} must be controlled by root")
    return path


def read_env(unit):
    pid = int(property_value(unit, "MainPID"))
    if pid <= 1:
        raise RuntimeError(f"{unit} must be running")
    return dict(item.split(b"=", 1) for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                if b"=" in item)


def control_key_bytes(path, control_uid):
    if path == EXISTING_CONTROL_KEY:
        if path.resolve() != path:
            raise PermissionError("Unexpected symlink in the existing control key path")
    else:
        root_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, control_uid)
                or info.st_mode & 0o027 or not 32 <= info.st_size <= 4096):
            raise PermissionError("Invalid worker control key ownership, mode, or size")
        key = stream.read(4097)
    if len(key) != info.st_size:
        raise PermissionError("Worker control key changed while reading")
    return key


def ensure_directory(path, mode, *, private_ok=False):
    path.mkdir(mode=mode, exist_ok=True)
    root_path(path)
    allowed = {mode, 0o700} if private_ok else {mode}
    if not path.is_dir() or stat.S_IMODE(path.stat().st_mode) not in allowed:
        raise PermissionError(f"{path} requires mode {mode:o}")


def replace(path, data, mode=0o644):
    root_path(path.parent)
    fd, name = tempfile.mkstemp(prefix=".swayz-rollout-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def stop_snapshot(*, with_generation=False):
    with sqlite3.connect(STOP.as_uri() + "?mode=ro", uri=True) as db:
        table = " JOIN stop_generation USING(id)" if with_generation else ""
        columns = "stopped,generation" if with_generation else "stopped"
        result = db.execute(f"SELECT {columns} FROM agent_control{table} WHERE id=1").fetchone()
    if result is None or result[0] != 1:
        raise PermissionError("Emergency stop must be engaged before arming")
    return result


def previous_files():
    files = {}
    for root, modules in ((CONTROL_APP, CONTROLS), (EXECUTOR, WORKER), (ACTIVATION, HANDOFF)):
        for module in modules:
            name = f"agent/{module}.py"
            files[root / name] = ("dev-agent/" + name, 0o644)
    for name in ("swayz_dispatch_slack_provider.py", "swayz_one_shot_window.py",
                 "swayz_prepare_reviewed_provider_job.py"):
        files[ACTIVATION / "deployment" / name] = ("dev-agent/deployment/" + name, 0o644)
    for name in (TIMER, DISPATCH):
        files[SYSTEMD / name] = ("dev-agent/deployment/" + name, 0o644)
    return files


def main():
    if os.geteuid() != 0 or property_value(CONTROL, "WorkingDirectory") != str(CONTROL_APP):
        raise PermissionError("Run from the root shell on the Swayz worker droplet")
    os.umask(0o022)
    if property_value(CONTROL, "User") != "swayzcontrol":
        raise PermissionError("Unexpected worker control account")
    for unit in (TIMER, DISPATCH, PROOF):
        require_inactive(unit)
    for path in (POLICY, DISPATCH_KEY, DROPIN, SYSTEMD / TIMER, SYSTEMD / DISPATCH):
        if os.path.lexists(path):
            raise FileExistsError(f"Review existing rollout file {path}")
    stop_snapshot()
    env = read_env(CONTROL)
    if env.get(b"SWAYZ_CONTROL_STOP_DB") != os.fsencode(STOP):
        raise PermissionError("Worker control points to a different emergency stop database")
    if any(not env.get(name) for name in (b"SWAYZ_DEVELOPMENT_TASK_DB", b"SWAYZ_DEVELOPMENT_JOB_DB",
                                           b"SWAYZ_HELD_TASK_DB")):
        raise PermissionError("Worker control development and held ledgers are required")
    user = pwd.getpwnam("swayzcontrol")
    auth_source = Path(os.fsdecode(env[b"SWAYZ_CONTROL_AUTH_KEY"]))
    auth_key = control_key_bytes(auth_source, user.pw_uid)
    config = json.loads(root_path(Path("/etc/swayz/trusted-executor.json")).read_bytes())
    if IMAGE not in config["approved_image_digests"]:
        raise PermissionError("Previously verified offline image is not approved")
    run("docker", "image", "inspect", "python@" + IMAGE)
    grant, worker = (root_path(PROVIDER / name) for name in
                     ("swayz_provider_grant_operator.py", "swayz_provider_worker_one_shot.py"))
    payloads = {}
    for path, (source, mode) in previous_files().items():
        root_path(path.parent)
        if os.path.lexists(path):
            root_path(path)
        payload = run("git", "-C", str(REPO), "show", RELEASE + ":" + source)
        if path.suffix == ".py":
            compile(payload, str(path), "exec")
        payloads[path] = payload, mode

    ensure_directory(ACTIVATION.parent / "reviewed-provider-metadata", 0o755, private_ok=True)
    for path, mode in ((ACTIVATION.parent / "slack-provider-claims", 0o700),
                       (Path("/var/lib/swayz-slack-provider-status"), 0o755),
                       (Path("/var/lib/swayz-slack-offline-permits"), 0o700)):
        ensure_directory(path, mode)
    root_path(POLICY.parent)
    root_path(DROPIN.parent.parent)
    DROPIN.parent.mkdir(mode=0o755, exist_ok=True)
    root_path(DROPIN.parent)
    fd = os.open(APPROVALS, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchown(fd, user.pw_uid, user.pw_gid)
    finally:
        os.close(fd)
    payloads[DISPATCH_KEY] = (auth_key, 0o600)
    payloads[DROPIN] = (f"[Service]\nEnvironment=SWAYZ_SLACK_APPROVAL_DB={APPROVALS}\n"
                        f"Environment=SWAYZ_SLACK_APPROVAL_OWNER_ID={OWNER}\n"
                        f"Environment=SWAYZ_SLACK_APPROVAL_CHANNEL_ID={CHANNEL}\n".encode(), 0o644)
    backup = Path(tempfile.mkdtemp(prefix="swayz-slack-worker-backup-", dir="/root"))
    applied = []
    enabling_timer = False
    try:
        for path, (payload, mode) in payloads.items():
            if path.exists():
                copy = backup / path.relative_to("/")
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, copy)
            replace(path, payload, mode)
            applied.append(path)
        run(PYTHON, "-B", "-c", "import agent.trusted_executor_entrypoint", cwd=EXECUTOR)
        run(PYTHON, "-B", "-c", "import agent.worker_control_server", cwd=CONTROL_APP)
        run("systemd-analyze", "verify", str(SYSTEMD / TIMER), str(SYSTEMD / DISPATCH))
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", CONTROL)
        for _ in range(30):
            if property_value(CONTROL, "ActiveState") == "active":
                with sqlite3.connect(APPROVALS.as_uri() + "?mode=ro", uri=True) as db:
                    ready = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='slack_run_approvals'").fetchone()
                if ready:
                    break
            time.sleep(1)
        else:
            raise RuntimeError("Control service did not initialise Slack approval intake")
        env = read_env(CONTROL)
        if any(env.get(name) != os.fsencode(value) for name, value in (
                (b"SWAYZ_SLACK_APPROVAL_DB", APPROVALS), (b"SWAYZ_SLACK_APPROVAL_OWNER_ID", OWNER),
                (b"SWAYZ_SLACK_APPROVAL_CHANNEL_ID", CHANNEL))):
            raise PermissionError("Running control service did not load the expected Slack identity")
        if (env.get(b"SWAYZ_CONTROL_AUTH_KEY") != os.fsencode(auth_source)
                or control_key_bytes(auth_source, user.pw_uid) != auth_key):
            raise PermissionError("Worker control key changed during rollout")
        generation = stop_snapshot(with_generation=True)[1]
        policy = {
            "enabled": True, "approval_db": str(APPROVALS), "control_auth_key": str(DISPATCH_KEY),
            "owner": OWNER, "channel": CHANNEL, "base_sha": BASE_SHA, "image_digest": IMAGE,
            "grant_script_sha256": hashlib.sha256(grant.read_bytes()).hexdigest(),
            "worker_script_sha256": hashlib.sha256(worker.read_bytes()).hexdigest(),
            "stop_generation": generation, "armed_at": int(time.time()) + 1,
        }
        replace(POLICY, (json.dumps(policy, sort_keys=True) + "\n").encode(), 0o600)
        applied.append(POLICY)
        run("/usr/bin/python3", "-B", "-c",
            "from swayz_dispatch_slack_provider import read_policy; assert read_policy()",
            cwd=ACTIVATION / "deployment")
        enabling_timer = True
        run("systemctl", "enable", "--now", TIMER)
        run("systemctl", "is-active", "--quiet", TIMER)
        if stop_snapshot(with_generation=True) != (1, generation):
            raise RuntimeError("Emergency stop changed during rollout")
    except BaseException:
        if POLICY in applied:
            POLICY.unlink(missing_ok=True)
            applied.remove(POLICY)
        if enabling_timer:
            run("systemctl", "disable", "--now", TIMER)
        for path in reversed(applied):
            copy = backup / path.relative_to("/")
            if copy.exists():
                replace(path, copy.read_bytes(), stat.S_IMODE(copy.stat().st_mode))
            else:
                path.unlink(missing_ok=True)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", CONTROL)
        raise
    print(f"SLACK_WORKER_ARMED stop=engaged generation={generation} backup={backup}")


if __name__ == "__main__":
    main()
