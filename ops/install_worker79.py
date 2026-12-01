"""Install the reviewed PR 79 worker files and verify a simulated failure."""
from contextlib import closing
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import pwd
import sqlite3
import stat
import subprocess
import tempfile
import time


RELEASE = "b9722b527f97002656b463d07971e6c6066a3d01"
BASE = "f8540ae553f6d1fe7fdba678d748da14bdc5b309"
REPO = Path("/root/swayz-github-source")
CONTROL = "swayz-worker-control.service"
TIMER = "swayz-slack-provider-dispatch.timer"
IDLE_UNITS = ("swayz-slack-provider-dispatch.service", "swayz-provider-stop-proof.service")
STOP = Path("/var/lib/swayzcontrol/state/stop.db")
POLICY = Path("/etc/swayz-collaboration/slack-provider-dispatch.json")
STATUS = Path("/var/lib/swayz-slack-provider-status")
CONTROL_APP = Path("/opt/swayz/control-app")
ACTIVATION = Path("/opt/swayz/activation-stage/dev-agent")
PROVIDER = Path("/opt/swayz/provider-only")
HEALTH = Path("/opt/swayz-health/report.py")
VENV_PYTHON = "/opt/swayz/control-venv/bin/python"

MODULES = {
    CONTROL_APP: ("slack_provider_dispatch", "slack_provider_status", "worker_control_service"),
    ACTIVATION: ("slack_provider_dispatch", "slack_provider_status"),
    PROVIDER: ("http_transport",),
}
SCRIPTS = ("swayz_dispatch_slack_provider.py",)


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


def replace(path, data, mode, gid):
    fd, name = tempfile.mkstemp(prefix=".swayz-review-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchown(stream.fileno(), 0, gid)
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


def check_simulation():
    # No real opener, credentials, grant, approval, or worker job is used.
    error = run("runuser", "-u", "swayzdev", "--", "/usr/bin/python3", "-B", "-c", """
from agent.http_transport import provider_transport
from urllib.error import HTTPError
from unittest.mock import Mock
opener = Mock()
opener.open.side_effect = HTTPError('https://example.invalid', 429, 'fixture', {}, None)
try:
    provider_transport('anthropic', {}, 'fixture', opener=opener)
except RuntimeError as exc:
    print('RuntimeError: ' + str(exc))
else:
    raise AssertionError('Expected simulated HTTP error')
opener.open.assert_called_once()
""", cwd=PROVIDER)
    run("/usr/bin/python3", "-B", "-c", """
from deployment.swayz_dispatch_slack_provider import command_failure
from agent.slack_provider_status import valid_detail
import sys
failure = command_failure('provider_worker', sys.argv[1])
assert (failure.stage, failure.code) == ('claude', 'http_429')
assert valid_detail('provider_dispatch_failed', {'stage': failure.stage, 'code': failure.code})
""", error.decode().strip(), cwd=ACTIVATION)
    run("runuser", "-u", "swayzcontrol", "--", VENV_PYTHON, "-B", "-c",
        "import agent.worker_control_server; from agent.slack_provider_status import read_failure_detail, valid_detail; "
        "assert valid_detail('provider_dispatch_failed', {'stage':'claude','code':'http_429'})", cwd=CONTROL_APP)


def notify(message):
    print(message, flush=True)
    try:
        protected(HEALTH)
        spec = importlib.util.spec_from_file_location("installed_swayz_health", HEALTH)
        reporter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reporter)
        reporter.send(reporter.WEBHOOK.read_text().strip(), message)
    except Exception as error:
        print("Health receipt unavailable:", type(error).__name__, flush=True)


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

    git = ["git", "--no-replace-objects", "-C", str(REPO)]
    run(*git, "fetch", "--quiet", "--no-tags", "https://github.com/kyzaswayz12-droid/swayz-ai-bridge.git", RELEASE)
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
        payload = run(*git, "show", RELEASE + ":" + source)
        if path.read_bytes() not in (run(*git, "show", BASE + ":" + source), payload):
            raise RuntimeError(f"Installed file differs from both reviewed revisions: {path}")
        compile(payload, str(path), "exec")
        payloads[path] = payload

    backup = Path(tempfile.mkdtemp(prefix="swayz-worker79-backup-", dir="/root"))
    applied = []
    try:
        run("systemctl", "stop", TIMER)
        ensure_dispatch_idle()
        for path, payload in payloads.items():
            old = path.read_bytes()
            if old == payload:
                continue
            previous = backup / path.relative_to("/")
            previous.parent.mkdir(parents=True, exist_ok=True)
            previous.write_bytes(old)
            info = path.stat()
            mode = stat.S_IMODE(info.st_mode)
            replace(path, payload, mode, info.st_gid)
            applied.append((path, previous, mode, info.st_gid))
        check_simulation()
        run("systemctl", "restart", CONTROL)
        wait_control(policy["approval_db"])
        if stopped_generation() != generation:
            raise RuntimeError("Emergency-stop generation changed during rollout")
        run("systemctl", "start", TIMER)
        run("systemctl", "is-active", "--quiet", TIMER)
    except BaseException:
        for path, previous, mode, gid in reversed(applied):
            replace(path, previous.read_bytes(), mode, gid)
        if applied:
            run("systemctl", "restart", CONTROL)
        run("systemctl", "start", TIMER)
        print(f"Worker install stopped; restored invocation's previous files. Backup {backup}", flush=True)
        raise
    notify(f"Swayz deployment | worker | LIVE | {RELEASE} | PR 79 | simulated Claude http_429 verified | STOP engaged")


if __name__ == "__main__":
    os.umask(0o077)
    if os.geteuid() != 0:
        raise SystemExit("Administrator access on the worker droplet is required")
    with open("/run/swayz-worker79.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        main()
