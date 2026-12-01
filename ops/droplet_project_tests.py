#!/usr/bin/env python3
"""Run the Swayz staging branch in a disposable container on its matching droplet."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REPO = "kyzaswayz12-droid/swayz-ai-bridge"
BASE = Path("/opt/swayz-project-tests")
STATE = Path("/var/lib/swayz-project-tests")
UNITS = Path("/etc/systemd/system")
HEALTH = Path("/opt/swayz-health/report.py")
UNIT = "swayz-project-tests"
OWNER_LABEL = "io.swayz.project-tests"
ROLES = ("bridge", "learner")
COMMON = ["pytest>=8,<10", "fastapi>=0.115,<1", "uvicorn>=0.30,<1", "httpx>=0.27,<1"]
EXTRA = ["numpy>=1.26,<3", "pandas>=2.2,<3", "scikit-learn>=1.4,<2", "websockets==16.0"]

# This runs as nobody, with a read-only root and no network. Candidate code is
# unpacked only inside this container. No host interpreter imports that code.
RUN_TESTS = r'''import json, os, re, subprocess, sys, tarfile, tempfile
from pathlib import Path
from xml.etree import ElementTree
os.umask(0o077)
with tempfile.TemporaryDirectory(dir="/tmp") as work:
    root = Path(work) / "repo"
    root.mkdir()
    total = 0
    prefix = None
    with tarfile.open("/candidate.tgz", "r|gz") as archive:
        for i, member in enumerate(archive):
            parts = member.name.rstrip("/").split("/")
            if prefix is None:
                prefix = parts[0]
            if (not prefix or parts[0] != prefix or any(p in ("", ".", "..") for p in parts)
                    or len(member.name) > 512 or i >= 20000 or member.size < 0):
                raise ValueError("invalid archive path or size")
            dest = root.joinpath(*parts[1:])
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile() or len(parts) == 1:
                raise ValueError("unexpected archive member type")
            total += member.size
            if total > 64 * 1024 * 1024:
                raise ValueError("archive exceeds workspace limit")
            dest.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            with archive.extractfile(member) as source, dest.open("xb") as out:
                shutil.copyfileobj(source, out)
    targets = ["tests"]
    if sys.argv[1] == "learner":
        targets = ["tests/test_continuous_scenarios.py", "tests/test_staged_promotion.py"]
        targets += sorted(str(p.relative_to(root)) for p in (root/"tests").glob("test_on_droplet_*.py"))
    xml = Path(work) / "results.xml"
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             "--junitxml=" + str(xml), *targets], cwd=root,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    report = {"cases": 0, "failed": []}
    if xml.is_file() and xml.stat().st_size <= 2 * 1024 * 1024:
        cases = list(ElementTree.parse(xml).iter("testcase"))
        report["cases"] = len(cases)
        for case in cases:
            if case.find("failure") is not None or case.find("error") is not None:
                name = case.get("name", "")
                if re.fullmatch(r"test_[A-Za-z0-9_]{1,96}", name):
                    report["failed"].append(name)
            if len(report["failed"]) >= 3:
                break
    print(json.dumps(report), flush=True)
    sys.exit(result.returncode or (0 if report["cases"] else 5))
'''


def run(*args, timeout=45):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def docker(*args, timeout=45):
    return run("/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args, timeout=timeout)


def fetch(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "swayz-project-tests"})
    with urllib.request.urlopen(request, timeout=25) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response exceeds configured size")
    return data


def head(role):
    ref = "refs/heads/ops/swayz-stage-" + role
    record = json.loads(fetch(f"https://api.github.com/repos/{REPO}/git/ref/heads/ops/swayz-stage-{role}", 32768))
    sha = record["object"]["sha"]
    if record["ref"] != ref or record["object"]["type"] != "commit" or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("unexpected staging ref")
    return sha


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def role_on_host():
    entry = run("systemctl", "show", "swayz-health-report.service", "-p", "ExecStart", "--value")
    roles = [role for role in ROLES if re.search(r"/opt/swayz-health/report\.py publish " + role + r"(?:\s|;|$)", entry)]
    if len(roles) != 1:
        raise ValueError("could not identify the installed Swayz health reporter")
    return roles[0]


def notify(message):
    spec = importlib.util.spec_from_file_location("installed_swayz_health_report", HEALTH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.send(mod.WEBHOOK.read_text().strip(), message)


def container_args(role, image, path):
    return [
        "create", "--name", UNIT + "-" + role, "--label", OWNER_LABEL + "=1",
        "--network=none", "--read-only", "--user=65534:65534", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=64", "--ulimit", "core=0",
        "--memory=" + ("160m" if role == "bridge" else "700m"),
        "--memory-swap=" + ("160m" if role == "bridge" else "700m"),
        "--cpus=" + ("0.35" if role == "bridge" else "0.65"),
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=96m,mode=1777",
        "--log-driver=local", "--log-opt", "max-size=64k", "--log-opt", "max-file=1",
        "--log-opt", "compress=false",
        "--mount", f"type=bind,source={path},target=/candidate.tgz,readonly",
        "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "OPENBLAS_NUM_THREADS=1",
        "-e", "OMP_NUM_THREADS=1", "-e", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        image, "python", "-IB", "/run-tests.py", role]


def cleanup(role):
    name = UNIT + "-" + role
    owned = docker("ps", "-aq", "--filter", "name=^/" + name + "$",
                   "--filter", "label=" + OWNER_LABEL + "=1")
    if owned:
        if not re.fullmatch(r"[0-9a-f]{12,64}", owned):
            raise ValueError("unexpected container identity")
        docker("rm", "-f", owned)


def test_revision(role, sha, image):
    archive = fetch(f"https://codeload.github.com/{REPO}/tar.gz/{sha}", 12 * 1024**2)
    name = UNIT + "-" + role
    cleanup(role)
    with tempfile.TemporaryDirectory(dir=STATE) as work:
        path = Path(work) / "candidate.tgz"
        path.write_bytes(archive)
        path.chmod(0o444)
        docker(*container_args(role, image, path))
        try:
            try:
                docker("start", name)
            except subprocess.CalledProcessError as exc:
                raise RuntimeError("Could not start isolated test container: " + exc.stderr.strip()[:800]) from exc
            try:
                code = int(docker("wait", name, timeout=300))
            except subprocess.TimeoutExpired:
                return "TIMEOUT after five minutes"
            if code not in (0, 1, 2, 3, 4, 5):
                return f"FAILED (container exited {code})"
            try:
                summary = json.loads(docker("logs", "--tail", "1", name))
                n = summary["cases"]
                failures = summary["failed"]
                if type(n) is not int or not 0 <= n <= 100000 or not isinstance(failures, list):
                    raise ValueError()
                names = [s for s in failures[:3] if isinstance(s, str) and re.fullmatch(r"test_[A-Za-z0-9_]{1,96}", s)]
            except (ValueError, KeyError, TypeError):
                return f"FAILED (no usable test summary, exit {code})"
            if code == 0 and n > 0 and not failures:
                atomic(STATE / (sha + ".tgz"), archive)
                return f"PASSED ({n} test cases)"
            return f"FAILED (pytest exit {code}, {n} test cases)" + (": " + ", ".join(names) if names else "")
        finally:
            cleanup(role)


def tick(role):
    with (STATE / "tick.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipt = STATE / ("result-" + role + ".json")
        saved = json.loads(receipt.read_text()) if receipt.exists() else {}
        def deliver():
            notify(f"Swayz code test | {role} | {saved['sha']} | {saved['result']}")
            saved["sent"] = True
            atomic(receipt, json.dumps(saved).encode())
        if saved and not saved["sent"]:
            deliver()
        sha = head(role)
        if saved.get("sha") == sha:
            return
        image = (BASE / "image").read_text().strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("invalid installed test image")
        result = test_revision(role, sha, image)
        saved = {"sha": sha, "result": result, "sent": False}
        atomic(receipt, json.dumps(saved).encode())
        if result.startswith("PASSED"):
            for candidate in STATE.glob("*.tgz"):
                if re.fullmatch(r"[0-9a-f]{40}\.tgz", candidate.name) and candidate.stem != sha:
                    candidate.unlink()
        deliver()


def build_image(role):
    base_image = "python:3.12-slim"
    deps = COMMON + (EXTRA if role == "learner" else [])
    with tempfile.TemporaryDirectory() as stage:
        build = Path(stage)
        (build / "run-tests.py").write_text(RUN_TESTS)
        (build / "run-tests.py").chmod(0o644)
        (build / "requirements.txt").write_text("\n".join(deps) + "\n")
        (build / "Dockerfile").write_text(
            "FROM " + base_image + "\nCOPY requirements.txt /tmp/requirements.txt\n"
            "RUN python -m pip install --no-cache-dir --only-binary=:all: -r /tmp/requirements.txt\n"
            "RUN touch /candidate.tgz\nCOPY run-tests.py /run-tests.py\nUSER 65534:65534\n")
        tag = "swayz-project-tests:" + role
        print("Preparing isolated test image; the first install can take several minutes.", flush=True)
        subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "build",
                        "--tag", tag, str(build)], check=True, timeout=900)
        image = docker("image", "inspect", "--format", "{{.Id}}", tag)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("unexpected test image")
    return image


def install(role):
    image = build_image(role)
    service = f"""[Unit]
Description=Test a Swayz project revision ({role})
After=network-online.target docker.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -IB {BASE}/tests.py tick {role}
TimeoutStartSec=8min
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths={STATE}
NoNewPrivileges=yes
UMask=0077
"""
    timer = """[Unit]
Description=Check the Swayz staging revision every three minutes
[Timer]
OnBootSec=3min
OnUnitInactiveSec=3min
AccuracySec=10s
[Install]
WantedBy=timers.target
"""
    BASE.mkdir(mode=0o755, exist_ok=True)
    with (STATE / "tick.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        atomic(BASE / "image", image.encode())
        atomic(BASE / "tests.py", Path(__file__).read_bytes(), 0o644)
        atomic(UNITS / (UNIT + ".service"), service.encode(), 0o644)
        atomic(UNITS / (UNIT + ".timer"), timer.encode(), 0o644)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", UNIT + ".timer")
    run("systemctl", "start", "--no-block", UNIT + ".service")
    print(f"Installed for {role}. First test queued. Read the result in the health channel.")


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run from the existing droplet administrator session.")
    args = sys.argv[1:]
    if args == ["install"]:
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (STATE / "install.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            install(role_on_host())
    elif len(args) == 2 and args[0] == "tick" and args[1] in ROLES:
        role = args[1]
        incident = STATE / ("incident-" + role)
        try:
            tick(role)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            category = type(exc).__name__
            if isinstance(exc, urllib.error.HTTPError):
                category += " HTTP " + str(exc.code)
            if not incident.exists() or incident.read_text() != category:
                notify(f"Swayz code test | {role} | infrastructure error ({category}). Retrying on next check.")
                atomic(incident, category.encode())
            raise
        incident.unlink(missing_ok=True)
    else:
        raise SystemExit("Usage: droplet_project_tests.py install")


if __name__ == "__main__":
    main()
