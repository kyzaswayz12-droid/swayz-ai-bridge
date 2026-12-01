#!/usr/bin/env python3
"""Enroll and apply owner-merged, locally tested Swayz application releases."""
import contextlib
import datetime
import fcntl
import hashlib
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

REPO = "kyzaswayz12-droid/swayz-ai-bridge"
REPO_ID = 1409415448
OWNER_ID = 338883180
START = {"bridge": "fb65fd244d350cf6fdb088b0d05e65614c4c4534",
         "learner": "5a8dde55e407261f45dc53529c6a547872967312"}
TEST_PIN = "d14360e83c1ca4ce05ccf09bc7d1937a728a3e38"
TEST_HASH = "3a6f2096bd717fa26321188ed760549f220d64218a7a3d9896160ffcab643ae7"
TEST_PROGRAM = Path("/opt/swayz-project-tests/tests.py")
TEST_STATE = Path("/var/lib/swayz-project-tests")
STATE = Path("/var/lib/swayz-app-releases")
BASE = Path("/opt/swayz-app-releases")
UNITS = Path("/etc/systemd/system")
UNIT = "swayz-app-releases"
BRIDGE = "swayz-bridge-upgrade-suggestions"
BRIDGE_PORT = "18004"
LEARNER = Path("/opt/swayz/continuous-learning")
PAPER = Path("/var/lib/swayz-continuous-learning")
CAPTURE = Path("/var/lib/swayz-market-capture")
INBOX = Path("/var/lib/swayz-scenario-inbox")
TEMPLATE = "swayz-continuous-learning@.service"
TICK = TEMPLATE.replace("@.", "@tick.")
TRAIN = TEMPLATE.replace("@.", "@train.")
TIMERS = ("swayz-continuous-learning-tick.timer", "swayz-continuous-learning-train.timer")
PATCH = "90-swayz-approved-release.conf"
LEARNER_UNIT_HASH = "1f0162269689699378adeaa34a9947268f3fea01d1e3d96558e65be94bd29c2e"
SOCKET = "unix:///var/run/docker.sock"


class Refused(Exception):
    """Only constant, operator-readable diagnostics go to the health channel."""


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def execute(*args, timeout=60, binary=False):
    result = subprocess.run(args, capture_output=True, timeout=timeout, check=True)
    return result.stdout if binary else result.stdout.decode().strip()


def system(*args, **kwargs):
    return execute("systemctl", *args, **kwargs)


def docker(*args, **kwargs):
    return execute("/usr/bin/docker", "--host", SOCKET, *args, **kwargs)


def fetch(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "swayz-app-releases"})
    with urllib.request.urlopen(req, timeout=25) as response:
        data = response.read(limit + 1)
    require(len(data) <= limit, "GitHub response exceeded the size limit")
    return data


def api(path):
    return json.loads(fetch("https://api.github.com/repos/" + REPO + "/" + path, 3 << 20))


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


def statefile(role):
    return STATE / (role + ".json")


def save(role, state):
    atomic(statefile(role), json.dumps(state, sort_keys=True).encode())


def tested_program():
    require(hashlib.sha256(TEST_PROGRAM.read_bytes()).hexdigest() == TEST_HASH,
            "installed staging runner differs from the verified version")
    spec = importlib.util.spec_from_file_location("swayz_installed_tests", TEST_PROGRAM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def revision(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value), "invalid commit identity")
    return value


def ref(role, kind):
    name = "ops/swayz-" + kind + "-" + role
    info = api("git/ref/heads/" + name)
    require(info["ref"] == "refs/heads/" + name and info["object"]["type"] == "commit", "unexpected GitHub ref")
    return revision(info["object"]["sha"])


def approval(role, sha, state, since):
    merged = ref(role, "release")
    if merged == state["release"]:
        return None
    query = "pulls?state=closed&base=ops%2Fswayz-release-" + role + "&head=" + REPO.split("/")[0] + "%3Aops%2Fswayz-stage-" + role + "&per_page=20"
    for row in api(query):
        if row.get("merge_commit_sha") != merged or row["head"]["sha"] != sha:
            continue
        pr = api("pulls/" + str(int(row["number"])))
        if not (pr.get("merged") is True and pr["merge_commit_sha"] == merged
                and (pr.get("merged_by") or {}).get("id") == OWNER_ID
                and pr["base"]["ref"] == "ops/swayz-release-" + role
                and pr["head"]["ref"] == "ops/swayz-stage-" + role
                and pr["head"]["sha"] == sha and pr["head"]["repo"]["id"] == REPO_ID
                and pr["base"]["repo"]["id"] == REPO_ID):
            continue
        when = datetime.datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00")).timestamp()
        if when < since or not 0 <= time.time() - when <= 86400:
            continue
        commit = api("git/commits/" + merged)
        candidate = api("git/commits/" + sha)
        require([p["sha"] for p in commit["parents"]] == [state["release"], sha]
                and commit["tree"]["sha"] == candidate["tree"]["sha"], "release ancestry or content differs from the tested candidate")
        return {"release": merged, "sha": sha, "pr": pr["number"]}
    return None


def archive_tree(raw, folder):
    """Materialize only bounded regular application files, never extract archive paths."""
    result = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for index, member in enumerate(tar):
            require(index < 20000, "archive entry limit exceeded")
            pieces = member.name.split("/", 2)
            if len(pieces) < 3 or pieces[1] != folder or member.isdir():
                continue
            name = pieces[2]
            require(member.isfile() and re.fullmatch(r"(?:[A-Za-z_0-9-]+/)*[A-Za-z_0-9-]+\.(?:py|tsv|csv|json)", name)
                    and name not in result and member.size <= 2 << 20,
                    "unsupported application file in release")
            total += member.size
            require(total <= 32 << 20, "application exceeds size limit")
            result[name] = tar.extractfile(member).read()
    require("__init__.py" in result, "application package missing")
    return result


def disk_tree(path):
    data = {}
    for p in path.rglob("*"):
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        require(not p.is_symlink(), "installed application contains a symlink")
        if p.is_file():
            require(p.stat().st_size <= 2 << 20, "installed application contains a large file")
            data[p.relative_to(path).as_posix()] = p.read_bytes()
    return data


def prepare_tree(role, state, sha, installed):
    folder = "app" if role == "bridge" else "trading"
    url = "https://codeload.github.com/" + REPO + "/tar.gz/"
    previous = archive_tree(fetch(url + state["sha"], 12 << 20), folder)
    candidate = archive_tree((TEST_STATE / (sha + ".tgz")).read_bytes(), folder)
    changed = {p for p in previous.keys() | candidate.keys() if previous.get(p) != candidate.get(p)}
    require(changed, "revision has no changes to this application")
    require(all(installed.get(p) == previous.get(p) for p in changed), "live files differ from the previous GitHub revision")
    require(all(installed.get(p) == candidate.get(p) for p in (set(installed) | set(candidate)) - changed),
            "unreconciled application files differ from the tested tree")
    path = BASE / role / sha
    path.parent.mkdir(mode=0o755, exist_ok=True)
    if path.exists():
        require(disk_tree(path) == candidate, "existing release directory differs from the tested tree")
        return path
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        root = Path(tmp) / folder
        root.mkdir(mode=0o755)
        for name, contents in candidate.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)
            target.chmod(0o644)
        for directory in root.rglob("*"):
            if directory.is_dir():
                directory.chmod(0o755)
        root.chmod(0o755)
        root.rename(path)
    return path


def read_container(name):
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "name=^/" + name + "$")
    if not ids:
        return None
    require(re.fullmatch(r"[0-9a-f]{64}", ids), "unexpected container identity")
    return json.loads(docker("inspect", ids))[0]


def bridge_health():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://localhost:" + BRIDGE_PORT + "/health", timeout=3) as response:
        require(json.load(response) == {"ok": True}, "bridge health endpoint failed")


def worker_stopped(cid):
    probe = ('from app.main import make_remote_control_client; '
             'assert make_remote_control_client().request("status")["stopped"] is True')
    try:
        docker("exec", "-w", "/srv", cid, "python", "-B", "-c", probe)
    except subprocess.CalledProcessError:
        raise Refused("worker STOP could not be verified") from None


def wait_bridge(cid):
    for _ in range(50):
        try:
            item = read_container(BRIDGE)
            if item and item["Id"] == cid and (not item["State"]["Running"] or item["State"]["Health"]["Status"] == "unhealthy"):
                break
            if item and item["Id"] == cid and item["State"]["Running"] and item["State"]["Health"]["Status"] == "healthy":
                bridge_health()
                worker_stopped(cid)
                return
        except (OSError, KeyError, Refused, ValueError):
            pass
        time.sleep(2)
    raise Refused("bridge failed its Docker or HTTP health check")


def validate_bridge(item, state):
    require(item and item["State"]["Running"] and item["Config"]["User"] == "bridge"
            and item["Config"]["WorkingDir"] == "/srv", "unexpected live bridge identity")
    host = item["HostConfig"]
    mounts = {m["Destination"]: m for m in item["Mounts"]}
    expected = {"/data", "/run/secrets/server.crt", "/run/secrets/control-auth.key"}
    if state.get("overlay"):
        expected.add("/srv/app")
        require(mounts.get("/srv/app", {}).get("Source") == str(BASE / "bridge" / state["sha"])
                and not mounts["/srv/app"]["RW"], "unexpected bridge application mount")
    require(set(mounts) == expected and all(m["Type"] == "bind" for m in mounts.values())
            and not any(mounts[k]["RW"] for k in expected if k.startswith("/run/secrets/"))
            and not host.get("Privileged") and not host.get("AutoRemove") and not host.get("CapAdd")
            and not host.get("Devices") and not host.get("VolumesFrom") and not host.get("Mounts")
            and host["NetworkMode"] == "bridge" and not host.get("PidMode")
            and host.get("PortBindings") == {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": BRIDGE_PORT}]},
            "unexpected bridge ports, mounts or permissions")
    bridge_health()


def installed_bridge(cid):
    stream = docker("cp", cid + ":/srv/app/.", "-", binary=True)
    root = {}
    with tarfile.open(fileobj=io.BytesIO(stream)) as tar:
        for m in tar:
            name = m.name.removeprefix("./")
            if m.isdir() or "__pycache__" in name.split("/") or name.endswith(".pyc"):
                continue
            require(m.isfile() and re.fullmatch(r"(?:[A-Za-z_0-9-]+/)*[A-Za-z_0-9-]+\.py", name)
                    and m.size <= 2 << 20, "unexpected live bridge file")
            root[name] = tar.extractfile(m).read()
    return root


def create_bridge(item, path, name):
    cfg = item["Config"].copy()
    host = item["HostConfig"].copy()
    cfg["Image"] = item["Image"]
    if cfg.get("Hostname") == item["Id"][:12]:
        cfg["Hostname"] = ""
    cfg["Labels"] = {**(cfg.get("Labels") or {}), "io.swayz.approved-revision": path.name}
    host["Binds"] = [b for b in host.get("Binds", []) if b.split(":")[1] != "/srv/app"]
    host["Binds"].append(str(path) + ":/srv/app:ro")
    version = docker("version", "--format", "{{.Server.APIVersion}}")
    require(re.fullmatch(r"[0-9]+\.[0-9]+", version), "unexpected Docker API version")
    import socket
    class Local(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(30)
            self.sock.connect("/var/run/docker.sock")
    with contextlib.closing(Local("localhost")) as conn:
        conn.request("POST", "/v" + version + "/containers/create?name=" + name,
                     json.dumps({**cfg, "HostConfig": host}), {"Content-Type": "application/json"})
        response = conn.getresponse()
        require(response.status == 201, "Docker declined the release container configuration")
        return json.loads(response.read())["Id"]


def learner_dropin():
    return UNITS / (TEMPLATE + ".d") / PATCH


def learner_root():
    root = BASE / "learner-root"
    root.mkdir(exist_ok=True)
    for name in ("usr", "dev", "proc", "sys", "run", "tmp", "etc", "var/lib", "opt/swayz/continuous-learning"):
        (root / name).mkdir(exist_ok=True, parents=True)
    for name in ("bin", "sbin", "lib", "lib64"):
        target = Path("/") / name
        if target.is_symlink() and not (root / name).is_symlink():
            (root / name).symlink_to(os.readlink(target))
    return root


def learner_override(path):
    real = LEARNER.resolve(strict=True)
    require(real.parent == LEARNER.parent and re.fullmatch("continuous-learning-[a-f0-9]{40}", real.name),
            "learner installation is outside its expected release directory")
    return (f"[Service]\nRootDirectory={learner_root()}\nMountAPIVFS=yes\nPrivateDevices=yes\n"
            "ProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectControlGroups=yes\n"
            "ProtectProc=invisible\nInaccessiblePaths=-/proc -/sys\nRestrictNamespaces=yes\nRestrictSUIDSGID=yes\n"
            "SystemCallFilter=~@mount @raw-io @reboot @swap open_by_handle_at\n"
            "BindReadOnlyPaths=/usr\n"
            f"BindReadOnlyPaths={real}/.venv:{LEARNER}/.venv {path}:{LEARNER}/trading\n"
            f"BindReadOnlyPaths={CAPTURE.resolve(strict=True)}:{CAPTURE} {INBOX.resolve(strict=True)}:{INBOX}\n"
            f"BindPaths={PAPER.resolve(strict=True)}:{PAPER}\n").encode()


def learner_tick():
    started = int(time.time())
    system("start", TICK, timeout=240)
    require(system("show", TICK, "-p", "Result", "--value") == "success", "learner tick failed")
    with contextlib.closing(sqlite3.connect((PAPER / "paper.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        row = db.execute("SELECT value FROM settings WHERE key='last_successful_tick'").fetchone()
    require(row and int(row[0]) >= started, "learner tick did not update its paper ledger")


def prepare(role, approved, state):
    sha = approved["sha"]
    tx = dict(approved)
    if role == "bridge":
        old = read_container(BRIDGE)
        validate_bridge(old, state)
        worker_stopped(old["Id"])
        prepare_tree(role, state, sha, installed_bridge(old["Id"]))
        tx.update(old=old["Id"], staged="swayz-release-" + sha[:16], backup="swayz-previous-" + old["Id"][:16])
        require(not read_container(tx["staged"]) and not read_container(tx["backup"]), "existing release container requires review")
    else:
        drop = learner_dropin()
        require((UNITS / TEMPLATE).is_file() and hashlib.sha256((UNITS / TEMPLATE).read_bytes()).hexdigest() == LEARNER_UNIT_HASH,
                "installed learner service differs from the reviewed unit")
        overrides = system("show", TICK, "-p", "DropInPaths", "--value").split()
        require(overrides == ([str(drop)] if state.get("overlay") else []), "unexpected additional learner service overrides")
        require(system("show", TRAIN, "-p", "DropInPaths", "--value").split() == overrides,
                "tick and training use different service overrides")
        if state.get("overlay"):
            old_path = BASE / role / state["sha"]
            require(drop.is_file() and drop.read_bytes() == learner_override(old_path), "learner release configuration drifted")
        else:
            require(not drop.exists() and LEARNER.resolve().name == "continuous-learning-" + START["learner"],
                    "unrecognized learner starting release")
            old_path = LEARNER / "trading"
        path = prepare_tree(role, state, sha, disk_tree(old_path))
        learner_override(path)
        require(all(system("is-active", timer) == "active" for timer in TIMERS), "learner timers are inactive")
        require(system("show", TRAIN, "-p", "ActiveState", "--value") == "inactive", "training is busy")
        tx["prior"] = drop.read_text() if drop.exists() else None
    return tx


def quiesce():
    system("stop", *TIMERS)
    for _ in range(120):
        if all(system("show", unit, "-p", "ActiveState", "--value") in ("inactive", "failed") for unit in (TICK, TRAIN)):
            return
        time.sleep(1)
    raise Refused("learner operation still active")


def install_override(data):
    path = learner_dropin()
    path.parent.mkdir(exist_ok=True)
    if data is None:
        path.unlink(missing_ok=True)
    else:
        atomic(path, data, 0o644)
    system("daemon-reload")


def apply(role, tx):
    path = BASE / role / tx["sha"]
    if role == "learner":
        quiesce()
        install_override(learner_override(path))
        learner_tick()
        system("start", *TIMERS)
        return
    before = read_container(BRIDGE)
    require(before and before["Id"] == tx["old"], "bridge changed during release")
    candidate = create_bridge(before, path, tx["staged"])
    docker("stop", tx["old"])
    docker("rename", tx["old"], tx["backup"])
    docker("rename", candidate, BRIDGE)
    docker("start", candidate)
    wait_bridge(candidate)


def rollback(role, tx):
    if role == "learner":
        try:
            quiesce()
        except Exception:
            system("start", *TIMERS)
            raise
        install_override(None if tx["prior"] is None else tx["prior"].encode())
        try:
            learner_tick()
        finally:
            system("start", *TIMERS)
        return
    for name in (BRIDGE, tx["staged"]):
        candidate = read_container(name)
        if candidate and candidate["Id"] != tx["old"]:
            require(candidate["Config"]["Labels"].get("io.swayz.approved-revision") == tx["sha"],
                    "unexpected container during recovery")
            docker("rm", "-f", candidate["Id"])
    if not read_container(BRIDGE):
        docker("rename", tx["old"], BRIDGE)
    docker("start", tx["old"])
    wait_bridge(tx["old"])


def update(role, state):
    if state.get("transaction"):
        tx = state["transaction"]
        rollback(role, tx)
        state.update(transaction=None, release=tx["release"], blocked=tx["sha"], message=f"ROLLED BACK | {tx['sha']} | previous application healthy")
        save(role, state)
        return
    if state.get("verify_baseline"):
        if role == "bridge":
            live = read_container(BRIDGE)
            validate_bridge(live, state)
            data = installed_bridge(live["Id"])
        else:
            require(LEARNER.resolve().name == "continuous-learning-" + START[role], "learner baseline path differs")
            require(hashlib.sha256((UNITS / TEMPLATE).read_bytes()).hexdigest() == LEARNER_UNIT_HASH,
                    "learner service definition differs from the reviewed version")
            data = disk_tree(LEARNER / "trading")
        expected = archive_tree(fetch("https://codeload.github.com/" + REPO + "/tar.gz/" + state["sha"], 12 << 20),
                                "app" if role == "bridge" else "trading")
        differences = sorted(p for p in set(expected) | set(data) if expected.get(p) != data.get(p))
        if differences:
            # Only repository-safe filenames can be included in a private diagnostic.
            names = [n for n in differences if re.fullmatch(r"[A-Za-z_0-9./-]{1,120}", n)]
            raise Refused("installed baseline differs in " + str(len(differences)) + " file(s): " + ", ".join(names[:8]))
        state.update(verify_baseline=False, message="BASELINE VERIFIED | " + state["sha"])
        save(role, state)
        return
    receipt = TEST_STATE / ("result-" + role + ".json")
    if not receipt.exists():
        return
    seen = json.loads(receipt.read_text())
    sha = revision(seen["sha"])
    if sha in (state["sha"], state.get("blocked")) or not seen["result"].startswith("PASSED ("):
        return
    if state.get("candidate") != sha:
        state.update(candidate=sha, since=int(time.time()), message="READY for release approval | " + sha)
        save(role, state)
        return
    approved = approval(role, sha, state, state["since"])
    if not approved:
        return
    if ref(role, "stage") != sha:
        return
    try:
        tx = prepare(role, approved, state)
    except Refused as error:
        state.update(blocked=sha, release=approved["release"], message="RELEASE HELD | " + sha + " | " + str(error))
        save(role, state)
        return
    if ref(role, "release") != approved["release"] or ref(role, "stage") != sha:
        return
    state["transaction"] = tx
    save(role, state)
    try:
        apply(role, tx)
    except Exception:
        update(role, state)
        return
    state.update(sha=sha, release=tx["release"], overlay=True, transaction=None,
                 message=f"LIVE | {sha} | PR {tx['pr']} | application health verified")
    save(role, state)


def poll(role):
    with (STATE / "lock").open("a") as lock, (TEST_STATE / "tick.lock").open("a") as testlock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fcntl.flock(testlock, fcntl.LOCK_EX)
        state = json.loads(statefile(role).read_text())
        monitor = tested_program()
        def flush():
            if state.get("message"):
                monitor.notify("Swayz deployment | " + role + " | " + state["message"])
                state["message"] = None
                save(role, state)
        # Restore an interrupted release even if external reporting is unavailable.
        if state.get("transaction"):
            update(role, state)
        flush()
        update(role, state)
        flush()


def install():
    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not TEST_PROGRAM.exists():
            data = fetch(f"https://raw.githubusercontent.com/{REPO}/{TEST_PIN}/ops/droplet_project_tests.py", 65536)
            require(hashlib.sha256(data).hexdigest() == TEST_HASH, "staging installer checksum mismatch")
            with tempfile.TemporaryDirectory(dir=STATE) as tmp:
                path = Path(tmp) / "tests.py"
                path.write_bytes(data)
                subprocess.run(["/usr/bin/python3", "-IB", str(path), "install"], check=True, timeout=1100)
        monitor = tested_program()
        role = monitor.role_on_host()
        BASE.mkdir(mode=0o755, exist_ok=True)
        with (STATE / "lock").open("a") as service_lock:
            fcntl.flock(service_lock, fcntl.LOCK_EX)
            if not statefile(role).exists():
                require(ref(role, "release") == START[role], "release branch already advanced; enrollment requires baseline review")
                save(role, {"sha": START[role], "release": START[role], "verify_baseline": True, "message": "ENROLLED | live updates require an approved release"})
            atomic(BASE / "release.py", Path(__file__).read_bytes(), 0o644)
            service = (f"[Unit]\nDescription=Apply owner-approved Swayz {role} releases\nAfter=network-online.target docker.service\n"
                       f"[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -IB {BASE}/release.py poll {role}\n"
                       "UMask=0022\nProtectHome=yes\nNoNewPrivileges=yes\nTimeoutStartSec=20min\n")
            timer = "[Unit]\nDescription=Check Swayz application releases\n[Timer]\nOnBootSec=2min\nOnUnitInactiveSec=3min\n[Install]\nWantedBy=timers.target\n"
            atomic(UNITS / (UNIT + ".service"), service.encode(), 0o644)
            atomic(UNITS / (UNIT + ".timer"), timer.encode(), 0o644)
        system("daemon-reload")
        system("enable", "--now", UNIT + ".timer")
        system("start", "--no-block", UNIT + ".service")
        print("Release enrollment installed for " + role + ". Check the private health channel.")


if __name__ == "__main__":
    require(os.geteuid() == 0, "administrator session required for installation")
    if sys.argv[1:] == ["install"]:
        install()
    elif len(sys.argv) == 3 and sys.argv[1] == "poll" and sys.argv[2] in START:
        selected = sys.argv[2]
        incident = STATE / ("incident-" + selected)
        try:
            poll(selected)
        except Exception as error:
            detail = str(error) if isinstance(error, Refused) else type(error).__name__
            if not incident.exists() or incident.read_text() != detail:
                tested_program().notify("Swayz deployment | " + selected + " | needs attention | " + detail + " | retry scheduled")
                atomic(incident, detail.encode())
            raise
        incident.unlink(missing_ok=True)
    else:
        raise SystemExit("Usage: droplet_releases.py install")
