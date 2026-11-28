"""Upgrade the live Swayz worker with a pinned offline paper-test profile."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time


RELEASE = "72967925da1740546ac1236852c4802af7c5cec5"
TRADING = "ceaee5bd192c98a9375edb868f5df4feb55110c0"
REPO = Path("/root/swayz-github-source")
CONTROL = "swayz-worker-control.service"
PROOF = "swayz-provider-stop-proof.service"
TIMER = "swayz-slack-provider-dispatch.timer"
DISPATCH = "swayz-slack-provider-dispatch.service"
PAUSE_UNITS = (DISPATCH, PROOF)
STOP = Path("/var/lib/swayzcontrol/state/stop.db")
POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
DROPIN = Path("/etc/systemd/system") / (CONTROL + ".d") / "91-slack-development.conf"
CONTROL_APP = Path("/opt/swayz/control-app")
ACTIVATION = Path("/opt/swayz/activation-stage/dev-agent")
PROVIDER = Path("/opt/swayz/provider-only")
EXECUTOR = Path("/opt/swayz/executor-app")
VENV_PYTHON = "/opt/swayz/control-venv/bin/python"
CONTROL_PATHS = ("control_authentication", "slack_approval", "slack_provider_dispatch",
                 "worker_control_server", "worker_control_service")
CONTEXT_PATHS = ("development_provider_context", "collaboration_cost_preview",
                 "cost_estimates", "reference_rates", "change_plan")
PROVIDER_PATHS = CONTEXT_PATHS + ("provider_stop_proof_socket", "split_provider_authority",
                                 "split_provider_transport", "providers")
ACTIVATION_PATHS = CONTEXT_PATHS + ("reviewed_provider_snapshot", "control_authentication",
                                    "slack_approval", "slack_provider_dispatch")
EXECUTOR_PATHS = ("fixed_docker_transport", "local_supervised_worker_service",
                  "supervised_lifecycle_adapter")
PROVIDER_SCRIPTS = ("swayz_provider_grant_operator.py", "swayz_provider_worker_one_shot.py")
ACTIVATION_SCRIPTS = ("swayz_dispatch_slack_provider.py", "swayz_prepare_reviewed_provider_job.py")
PROFILE = {
    "repository": str(REPO),
    "base_sha": TRADING,
    "source_files": ["trading/risk.py"],
    "baseline_files": ["trading/__init__.py", "trading/risk.py", "trading/atomic_executor.py",
                       "trading/engine.py", "trading/transactional_ledger.py", "trading/quote_policy.py"],
    "editable_files": ["tests/test_paper_risk_regression.py", "tests/test_paper_order_regression.py",
                       "tests/test_paper_kill_switch.py"],
}


def run(*args, cwd=None, timeout=45):
    return subprocess.check_output(args, cwd=cwd, timeout=timeout)


def unit_property(unit, key):
    return run("systemctl", "show", unit, "-p", key, "--value").decode().strip()


def protected(path):
    if path.resolve() != path:
        raise PermissionError(f"Unexpected symlink at {path}")
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError(f"Path is writable outside root: {part}")


def read_generation():
    with sqlite3.connect(STOP.as_uri() + "?mode=ro", uri=True) as conn:
        row = conn.execute("SELECT stopped,generation FROM agent_control JOIN stop_generation USING(id) WHERE id=1").fetchone()
    if row is None or row[0] != 1:
        raise PermissionError("Emergency stop must be engaged")
    return row[1]


def replace(path, data, mode):
    fd, name = tempfile.mkstemp(prefix=".swayz-development-", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def release_files():
    files = {}
    for root, modules in ((CONTROL_APP, CONTROL_PATHS), (ACTIVATION, ACTIVATION_PATHS),
                          (PROVIDER, PROVIDER_PATHS), (EXECUTOR, EXECUTOR_PATHS)):
        for module in modules:
            relative = "agent/" + module + ".py"
            files[root / relative] = relative
    for root, scripts in ((ACTIVATION, ACTIVATION_SCRIPTS), (PROVIDER, PROVIDER_SCRIPTS)):
        for script in scripts:
            relative = "deployment/" + script
            files[root / relative] = relative
    return files


def wait_control(approval_db):
    from contextlib import closing
    database = Path(approval_db)
    for _ in range(20):
        if unit_property(CONTROL, "ActiveState") == "active":
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
                table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='slack_development_approvals'").fetchone()
            if table:
                return
        time.sleep(1)
    raise RuntimeError("Worker did not initialise development approval intake")


def main():
    if os.geteuid() != 0 or unit_property(CONTROL, "WorkingDirectory") != str(CONTROL_APP):
        raise PermissionError("Run as root on the Swayz worker droplet")
    if any(unit_property(unit, "ActiveState") != "inactive" for unit in PAUSE_UNITS):
        raise RuntimeError("Wait for any active provider dispatch to finish")
    if unit_property(TIMER, "ActiveState") != "active":
        raise RuntimeError("Expected the currently installed Slack dispatcher timer")
    protected(POLICY)
    policy = json.loads(POLICY.read_bytes())
    generation = read_generation()
    if policy.get("enabled") is not True or policy["stop_generation"] != generation:
        raise PermissionError("Existing dispatcher policy must be armed at the current generation")
    if "development" in policy or os.path.lexists(DROPIN):
        raise FileExistsError("Development policy already exists")
    protected(DROPIN.parent)
    protected(REPO / ".git" / "config")
    payloads = {}
    for path, source in release_files().items():
        protected(path.parent)
        if os.path.lexists(path):
            protected(path)
        contents = run("git", "-C", str(REPO), "show", RELEASE + ":dev-agent/" + source)
        compile(contents, str(path), "exec")
        payloads[path] = contents, 0o644
    policy["development"] = PROFILE
    for filename, field in zip(PROVIDER_SCRIPTS, ("grant_script_sha256", "worker_script_sha256")):
        policy[field] = hashlib.sha256(payloads[PROVIDER / "deployment" / filename][0]).hexdigest()
    payloads[DROPIN] = (b"[Service]\nEnvironment=SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED=1\n", 0o644)
    payloads[POLICY] = ((json.dumps(policy, sort_keys=True) + "\n").encode("utf-8"), 0o600)

    backup = Path(tempfile.mkdtemp(prefix="swayz-development-worker-backup-", dir="/root"))
    applied = []
    run("systemctl", "stop", TIMER)
    try:
        if any(unit_property(unit, "ActiveState") != "inactive" for unit in PAUSE_UNITS):
            raise RuntimeError("Provider dispatch started before timer pause")
        for path, (data, mode) in payloads.items():
            if path.is_file():
                copy = backup / path.relative_to("/")
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, copy)
            replace(path, data, mode)
            applied.append(path)
        for root, python, code in (
            (CONTROL_APP, VENV_PYTHON, "import agent.worker_control_server"),
            (PROVIDER, "/usr/bin/python3", "import agent.provider_stop_proof_socket; import agent.split_provider_transport"),
            (EXECUTOR, VENV_PYTHON, "import agent.trusted_executor_entrypoint"),
            (ACTIVATION, "/usr/bin/python3",
             "from types import SimpleNamespace; from deployment.swayz_dispatch_slack_provider import "
             "read_policy, development_inputs; development_inputs(SimpleNamespace("
             "task='Offline paper risk regression preflight', receipt_sha256='a'*64), read_policy())"),
        ):
            run(python, "-B", "-c", code, cwd=str(root))
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", CONTROL)
        wait_control(policy["approval_db"])
        if read_generation() != generation:
            raise RuntimeError("Emergency stop changed during rollout")
        run("systemctl", "start", TIMER)
        run("systemctl", "is-active", "--quiet", TIMER)
    except BaseException:
        subprocess.run(["systemctl", "stop", TIMER], check=False, timeout=30)
        for path in reversed(applied):
            previous = backup / path.relative_to("/")
            if previous.is_file():
                replace(path, previous.read_bytes(), stat.S_IMODE(previous.stat().st_mode))
            else:
                path.unlink(missing_ok=True)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", CONTROL)
        run("systemctl", "start", TIMER)
        raise
    print(f"SLACK_DEVELOPMENT_WORKER_READY stop=engaged base={TRADING} backup={backup}")


if __name__ == "__main__":
    os.umask(0o077)
    main()
