"""Restore known OpenAI request settings and log safe provider failure details."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

REPO = "/root/swayz-github-source"
TIMER = "swayz-slack-provider-dispatch.timer"
PROOF = "swayz-provider-stop-proof.service"
DISPATCH = "swayz-slack-provider-dispatch.service"
FILES = {
    Path("/opt/swayz/provider-only/agent/providers.py"): "dev-agent/agent/providers.py",
    Path("/opt/swayz/activation-stage/dev-agent/deployment/swayz_dispatch_slack_provider.py"):
        "dev-agent/deployment/swayz_dispatch_slack_provider.py",
}

def run(*args):
    return subprocess.check_output(args, timeout=40)

def state(unit):
    return run("systemctl", "show", unit, "-p", "ActiveState", "--value").decode().strip()

def replace(path, payload):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staging = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)

def main(commit):
    if os.geteuid() != 0 or state(TIMER) != "active":
        raise PermissionError("Run on the active worker droplet as root")
    payloads = {}
    for target, source in FILES.items():
        if not target.is_file() or any(
            p.is_symlink() or p.stat().st_uid != 0 or p.stat().st_mode & 0o022
            for p in (target, *target.parents)
        ):
            raise PermissionError("Expected a protected worker installation")
        payload = run("git", "-C", REPO, "show", commit + ":" + source)
        compile(payload, str(target), "exec")
        payloads[target] = payload
    backup = Path(tempfile.mkdtemp(prefix="swayz-provider-settings-backup-", dir="/root"))
    applied = []
    run("systemctl", "stop", TIMER)
    try:
        if any(state(unit) not in ("inactive", "failed") for unit in (PROOF, DISPATCH)):
            raise RuntimeError("A provider job is still running")
        for target, payload in payloads.items():
            shutil.copy2(target, backup / target.name)
            replace(target, payload)
            applied.append(target)
    except BaseException:
        for target in reversed(applied):
            replace(target, (backup / target.name).read_bytes())
        raise
    finally:
        run("systemctl", "start", TIMER)
    print(f"SLACK_PROVIDER_SETTINGS_UPDATED backup={backup}")

if __name__ == "__main__":
    import sys
    main(sys.argv[1])
