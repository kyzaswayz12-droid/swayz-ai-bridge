"""Exercise both release adapters on disposable, GitHub-hosted Ubuntu fixtures."""
import importlib.util
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile

here = Path(__file__).resolve()
if __name__ != "__main__" or here.parts[:4] != ("/", "home", "runner", "work") or os.environ.get("SUDO_USER") != "runner":
    raise SystemExit("This integration fixture runs on a GitHub-hosted runner only.")

spec = importlib.util.spec_from_file_location("release", here.with_name("droplet_releases.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
ROLE = sys.argv[1]
START = r.START[ROLE]
GOOD = "a" * 40
BAD = "b" * 40


def archive(folder, files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as store:
        for name, value in files.items():
            entry = tarfile.TarInfo("repo/" + folder + "/" + name)
            entry.size = len(value)
            store.addfile(entry, io.BytesIO(value))
    return data.getvalue()


def check_releases(folder, files, key, improved, broken):
    archives = {}
    for sha, content in ((START, files[key]), (GOOD, improved), (BAD, broken)):
        archives[sha] = archive(folder, {**files, key: content})
        (r.TEST_STATE / (sha + ".tgz")).write_bytes(archives[sha])
    r.fetch = lambda url, limit: archives[url.rsplit("/", 1)[1]]
    state = {"sha": START}
    first = r.prepare(ROLE, {"sha": GOOD, "release": GOOD, "pr": 1}, state)
    r.apply(ROLE, first)
    state.update(sha=GOOD, overlay=True)
    if ROLE == "bridge":
        assert r.installed_bridge(r.read_container(r.BRIDGE)["Id"])[key] == improved
    else:
        assert (r.PAPER / "version").read_text() == "updated"
        assert not (r.PAPER / "host-visible").exists()
    second = r.prepare(ROLE, {"sha": BAD, "release": BAD, "pr": 2}, state)
    try:
        r.apply(ROLE, second)
    except Exception as error:
        print("Unhealthy candidate detected:", type(error).__name__, flush=True)
    else:
        raise AssertionError("Expected application health failure")
    r.rollback(ROLE, second)
    if ROLE == "bridge":
        assert r.installed_bridge(r.read_container(r.BRIDGE)["Id"])[key] == improved
    else:
        assert (r.PAPER / "version").read_text() == "updated"
        assert all(r.system("is-active", t) == "active" for t in r.TIMERS)
    print(ROLE, "live switch, health detection and restoration passed", flush=True)


def bridge(root):
    r.BRIDGE = "swayz-ci-app-release-bridge"
    r.BRIDGE_PORT = "18864"
    build = root / "docker"
    build.mkdir()
    source = (b"from http.server import BaseHTTPRequestHandler, HTTPServer\n"
              b"class Handler(BaseHTTPRequestHandler):\n def do_GET(self):\n"
              b"  self.send_response(200); self.end_headers(); self.wfile.write(b'{\"ok\": true}')\n"
              b"class Worker:\n def request(self, action):\n  return {'stopped': action == 'status'}\n"
              b"def make_remote_control_client(): return Worker()\n"
              b"if __name__ == '__main__': HTTPServer(('0.0.0.0',8000),Handler).serve_forever()\n")
    files = {"__init__.py": b"", "main.py": source}
    (build / "app").mkdir()
    for name, value in files.items():
        (build / "app" / name).write_bytes(value)
    (build / "Dockerfile").write_text("FROM python:3.12-slim\nRUN useradd -u 10001 bridge\nWORKDIR /srv\nCOPY app /srv/app\nUSER bridge\n"
        "HEALTHCHECK --interval=1s --timeout=2s --retries=2 CMD python -c \"import urllib.request; urllib.request.urlopen('http://localhost:8000/health')\"\n"
        "CMD [\"python\",\"-B\",\"-m\",\"app.main\"]\n")
    r.docker("build", "-t", "swayz-ci-release-probe", str(build), timeout=180)
    volumes = root / "mounts"
    volumes.mkdir()
    for name in ("server.crt", "control-auth.key"):
        (volumes / name).touch()
    (volumes / "data").mkdir()
    cid = r.docker("run", "-d", "--name", r.BRIDGE, "--network", "bridge", "-p", "127.0.0.1:" + r.BRIDGE_PORT + ":8000",
                   "-v", str(volumes / "data") + ":/data",
                   "-v", str(volumes / "server.crt") + ":/run/secrets/server.crt:ro",
                   "-v", str(volumes / "control-auth.key") + ":/run/secrets/control-auth.key:ro", "swayz-ci-release-probe")
    r.wait_bridge(cid)
    check_releases("app", files, "main.py", source + b"# tested update\n", b"raise SystemExit(3)\n")


def learner(root):
    r.LEARNER = root / "continuous-learning"
    r.PAPER = Path("/var/lib/swayz-ci-release-paper")
    r.CAPTURE = root / "captures"
    r.INBOX = root / "inbox"
    r.UNITS = Path("/run/systemd/system")
    r.TEMPLATE = "swayz-ci-release@.service"
    r.TICK = r.TEMPLATE.replace("@.", "@tick.")
    r.TRAIN = r.TEMPLATE.replace("@.", "@train.")
    r.TIMERS = tuple("swayz-ci-release-" + k + ".timer" for k in ("tick", "train"))
    r.CAPTURE.mkdir()
    r.INBOX.mkdir()
    real = root / ("continuous-learning-" + START)
    real.mkdir()
    r.LEARNER.symlink_to(real)
    r.execute("/usr/bin/python3", "-m", "venv", "--without-pip", real / ".venv")
    probe = root / "only-on-host"
    probe.touch()
    r.execute("/usr/bin/python3", "-m", "pip", "--python", real / ".venv/bin/python", "install",
              "--only-binary=:all:", "numpy>=1.26,<3", "pandas>=2.2,<3", "scikit-learn>=1.4,<2", timeout=150)
    raw = r.fetch("https://codeload.github.com/" + r.REPO + "/tar.gz/" + START, 12 << 20)
    files = r.archive_tree(raw, "trading")
    source = files["scenarios/continuous.py"]
    improved = source + f"\nif __name__ == '__main__':\n    assert not Path('{probe}').exists()\n    Path('{r.PAPER}/version').write_text('updated')\n".encode()
    for name, content in files.items():
        dest = real / "trading" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    unit = (f"[Service]\nType=oneshot\nWorkingDirectory={r.LEARNER}\nStateDirectory={r.PAPER.name}\n"
            f"ExecStart={r.LEARNER}/.venv/bin/python -B -m trading.scenarios.continuous %i --database {r.PAPER}/paper.sqlite3 --captures {r.CAPTURE} --inbox {r.INBOX}\n"
            "ProtectHome=yes\nProtectSystem=strict\nPrivateNetwork=yes\nPrivateTmp=yes\n"
            "NoNewPrivileges=yes\nCapabilityBoundingSet=CAP_DAC_READ_SEARCH\nUMask=0077\n"
            f"ReadOnlyPaths={r.CAPTURE} {r.INBOX}\n")
    (r.UNITS / r.TEMPLATE).write_text(unit)
    import hashlib
    r.LEARNER_UNIT_HASH = hashlib.sha256(unit.encode()).hexdigest()
    for kind, timer in zip(("tick", "train"), r.TIMERS):
        (r.UNITS / timer).write_text(f"[Timer]\nOnActiveSec=1d\nUnit={r.TEMPLATE.replace('@.', '@' + kind + '.')}\n")
    r.system("daemon-reload")
    r.system("start", *r.TIMERS)
    r.learner_tick()
    try:
        check_releases("trading", files, "scenarios/continuous.py", improved, b"raise SystemExit(3)\n")
    finally:
        for unit in (r.TICK,r.TRAIN):
            print(r.execute("journalctl", "-u", unit, "-n", "12", "--no-pager"), flush=True)
        r.system("stop", *r.TIMERS)


with tempfile.TemporaryDirectory(dir="/opt", prefix="swayz-ci-release-") as directory:
    root = Path(directory)
    root.chmod(0o755)
    r.STATE = root / "state"
    r.BASE = root / "releases"
    r.TEST_STATE = root / "tested"
    for path in (r.STATE,r.BASE,r.TEST_STATE):
        path.mkdir()
    if ROLE == "learner":
        learner(root)
    elif ROLE == "bridge":
        bridge(root)
    else:
        raise ValueError("Unknown fixture")
