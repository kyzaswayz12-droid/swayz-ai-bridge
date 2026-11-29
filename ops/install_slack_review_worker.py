"""Install Slack review-patch delivery on the existing worker droplet."""
from contextlib import closing
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import subprocess
import tempfile
import time


RELEASE = "72212018fff63778d10d75c3f0afb7d351c60c1e"
REPO = Path("/root/swayz-github-source")
CONTROL = "swayz-worker-control.service"
TIMER = "swayz-slack-provider-dispatch.timer"
IDLE_UNITS = ("swayz-slack-provider-dispatch.service", "swayz-provider-stop-proof.service")
STOP = Path("/var/lib/swayzcontrol/state/stop.db")
POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
STATUS = Path("/var/lib/swayz-slack-provider-status")
CONTROL_APP = Path("/opt/swayz/control-app")
ACTIVATION = Path("/opt/swayz/activation-stage/dev-agent")
VENV_PYTHON = "/opt/swayz/control-venv/bin/python"

MODULES = {
    CONTROL_APP: ("slack_provider_dispatch", "slack_provider_status", "worker_control_service"),
    ACTIVATION: ("development_provider_context", "slack_provider_dispatch", "slack_provider_status"),
}
SCRIPTS = ("swayz_dispatch_slack_provider.py", "swayz_prepare_reviewed_provider_job.py")


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, timeout=45)


def property_value(unit, name):
    return run("systemctl", "show", unit, "-p", name, "--value").decode().strip()


def protected(path):
    if path.resolve() != path:
        raise PermissionError(f"Unexpected symlink at {path}")
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError(f"Path is writable outside root: {part}")


def stopped_generation():
    with closing(sqlite3.connect(STOP.as_uri() + "?mode=ro", uri=True)) as db:
        state = db.execute(
            "SELECT stopped,generation FROM agent_control JOIN stop_generation USING(id) WHERE id=1"
        ).fetchone()
    if state is None or state[0] != 1:
        raise PermissionError("Expected the deployed emergency stop to be engaged")
    return state[1]


def replace(path, data, mode):
    fd, name = tempfile.mkstemp(prefix=".swayz-review-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def ensure_dispatch_idle():
    if any(property_value(unit, "ActiveState") != "inactive" for unit in IDLE_UNITS):
        raise RuntimeError("Wait until the current Slack dispatch has finished")


def wait_control(approval_db):
    for _ in range(20):
        if property_value(CONTROL, "ActiveState") == "active":
            with closing(sqlite3.connect(Path(approval_db).as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='slack_development_approvals'").fetchone():
                    return
        time.sleep(1)
    raise RuntimeError("Worker control did not initialise Slack approvals")


def main():
    if (os.geteuid() != 0 or property_value(CONTROL, "WorkingDirectory") != str(CONTROL_APP)
            or property_value(CONTROL, "User") != "swayzcontrol"):
        raise PermissionError("Run as root on the Swayz worker droplet")
    group = property_value(CONTROL, "Group")
    group_id = pwd.getpwnam("swayzcontrol").pw_gid
    if group:
        import grp
        if grp.getgrnam(group).gr_gid != group_id:
            raise PermissionError("Unexpected control service group")
    run("systemctl", "is-active", "--quiet", CONTROL)
    run("systemctl", "is-active", "--quiet", TIMER)
    ensure_dispatch_idle()
    for path in (REPO / ".git" / "config", POLICY, STATUS):
        protected(path)
    generation = stopped_generation()
    policy = json.loads(POLICY.read_bytes())
    if policy.get("enabled") is not True or policy.get("stop_generation") != generation or "development" not in policy:
        raise PermissionError("Expected the existing armed development policy")

    files = {
        root / "agent" / (name + ".py"): "dev-agent/agent/" + name + ".py"
        for root, modules in MODULES.items() for name in modules
    }
    files.update({ACTIVATION / "deployment" / name: "dev-agent/deployment/" + name for name in SCRIPTS})
    payloads = {}
    for path, source in files.items():
        protected(path)
        if not path.is_file():
            raise PermissionError(f"Expected installed module at {path}")
        payload = run("git", "-C", str(REPO), "show", RELEASE + ":" + source)
        compile(payload, str(path), "exec")
        payloads[path] = payload

    backup = Path(tempfile.mkdtemp(prefix="swayz-review-worker-backup-", dir="/root"))
    applied = []
    try:
        run("systemctl", "stop", TIMER)
        ensure_dispatch_idle()
        for path, payload in payloads.items():
            previous = backup / path.relative_to("/")
            previous.parent.mkdir(parents=True, exist_ok=True)
            previous.write_bytes(path.read_bytes())
            mode = stat.S_IMODE(path.stat().st_mode)
            replace(path, payload, mode)
            applied.append((path, previous, mode))
        run(VENV_PYTHON, "-B", "-c", "import agent.worker_control_server", cwd=str(CONTROL_APP))
        run("/usr/bin/python3", "-B", "-c",
            "from types import SimpleNamespace; "
            "from deployment.swayz_dispatch_slack_provider import read_policy, development_inputs; "
            "development_inputs(SimpleNamespace(task='Check approved Python context', "
            "receipt_sha256='a'*64), read_policy())", cwd=str(ACTIVATION))
        run("systemctl", "restart", CONTROL)
        wait_control(policy["approval_db"])
        if stopped_generation() != generation:
            raise RuntimeError("Emergency-stop generation changed during rollout")
        run("systemctl", "start", TIMER)
        run("systemctl", "is-active", "--quiet", TIMER)
    except BaseException:
        for path, previous, mode in reversed(applied):
            replace(path, previous.read_bytes(), mode)
        if applied:
            run("systemctl", "restart", CONTROL)
        run("systemctl", "start", TIMER)
        print(f"SLACK_REVIEW_WORKER_ROLLED_BACK backup={backup}")
        raise
    print(f"SLACK_REVIEW_WORKER_LIVE stop=engaged backup={backup}")


if __name__ == "__main__":
    os.umask(0o077)
    main()
