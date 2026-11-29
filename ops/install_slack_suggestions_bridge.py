"""Install Slack upgrade suggestions on the bridge droplet."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
import urllib.request


RELEASE = "f8540ae553f6d1fe7fdba678d748da14bdc5b309"
OLD = "swayz-bridge-review-patches"
NEW = "swayz-bridge-upgrade-suggestions"
BASE = "swayz-bridge:upgrade-suggestions-base"
IMAGE = "swayz-bridge:upgrade-suggestions"
SOCKET = "/var/run/docker.sock"
HEALTH = "http://127.0.0.1:18004/health"
FILES = ("control.py", "remote_control_client.py", "worker_control_dispatch.py")
STATUS = """from app.main import make_remote_control_client
assert make_remote_control_client().request("status")["stopped"] is True
"""
REQUIRED_FLAGS = ("SWAYZ_SLACK_COMPLETION_REPORTS_ENABLED",
                  "SWAYZ_CONTROL_ROUTING_ENABLED", "SWAYZ_REMOTE_CONTROL_ENABLED",
                  "SWAYZ_SLACK_DEVELOPMENT_INTAKE_ENABLED")


class DockerConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def command(*argv, timeout=45):
    result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{argv[0]} {argv[3] if argv[0] == 'docker' else argv[1]} failed (exit {result.returncode})")
    return result.stdout


def docker(*argv, timeout=45):
    return command("docker", "-H", "unix://" + SOCKET, *argv, timeout=timeout)


def inspect(name):
    return json.loads(docker("container", "inspect", name))[0]


def create_candidate(config, host_config):
    version = docker("version", "--format", "{{.Server.APIVersion}}").decode().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+", version):
        raise RuntimeError("Unexpected Docker API version")
    connection = DockerConnection("localhost", timeout=30)
    try:
        connection.request("POST", f"/v{version}/containers/create?name={NEW}",
                           json.dumps({**config, "HostConfig": host_config}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        body = response.read()
        if response.status != 201:
            raise RuntimeError(f"Docker candidate creation returned HTTP {response.status}")
        if not json.loads(body).get("Id"):
            raise RuntimeError("Docker candidate identity unavailable")
    finally:
        connection.close()


def check_health():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(HEALTH, timeout=2) as response:
        if json.load(response) != {"ok": True}:
            raise RuntimeError("Bridge returned an unexpected health response")


def check_control(name):
    code = STATUS
    if name == NEW:
        code += 'assert make_remote_control_client().request("suggest")["action"] == "suggest"\n'
    docker("exec", "-w", "/srv", name, "python", "-B", "-c", code)


def wait_for_health():
    for _ in range(30):
        try:
            check_health()
            return
        except (OSError, ValueError, RuntimeError):
            time.sleep(1)
    raise RuntimeError("Bridge health check did not recover")


def build(repo, image_id):
    with tempfile.TemporaryDirectory(prefix="swayz-slack-bridge-") as directory:
        root = Path(directory)
        app = root / "app"
        app.mkdir()
        app.chmod(0o755)
        for name in FILES:
            payload = command("git", "-C", repo, "show", RELEASE + ":app/" + name)
            compile(payload, name, "exec")
            target = app / name
            target.write_bytes(payload)
            target.chmod(0o644)
        (root / "Dockerfile").write_text(f"FROM {BASE}\nCOPY app/ /srv/app/\n")
        docker("image", "tag", image_id, BASE)
        docker("build", "--network", "none", "--pull=false", "-t", IMAGE, str(root), timeout=240)


def main():
    if os.geteuid() != 0 or socket.gethostname().split(".", 1)[0] != "swayz-ai-bridge":
        raise PermissionError("Run as root on the swayz-ai-bridge droplet")
    repo = os.environ["SWAYZ_BRIDGE_ROLLOUT_REPO"]
    old = inspect(OLD)
    config = old["Config"].copy()
    host = old["HostConfig"].copy()
    if (old["State"]["Running"] is not True or config["User"] != "bridge"
            or config["WorkingDir"] != "/srv" or host["NetworkMode"] != "bridge"
            or host["AutoRemove"] or host["Privileged"] or host.get("ContainerIDFile")
            or host["PortBindings"] != {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18004"}]}
            or {m["Destination"] for m in old["Mounts"]} != {"/data", "/run/secrets/server.crt",
                                                             "/run/secrets/control-auth.key"}
            or any(m["Type"] != "bind" for m in old["Mounts"])):
        raise PermissionError("Live bridge configuration differs from the expected deployment")
    names = [entry.split("=", 1)[0] for entry in config["Env"]]
    if len(names) != len(set(names)):
        raise PermissionError("Bridge environment contains repeated keys")
    env = dict(entry.split("=", 1) for entry in config["Env"])
    owner = "U0C8E2C78CQ"
    if (env.get("ALLOWED_CHANNEL_ID", "").strip() != "C0C7PBGNBLL"
            or owner not in re.split(r"[,\s]+", env.get("ALLOWED_USER_IDS", ""))
            or any(env.get(name) != "1" for name in REQUIRED_FLAGS)):
        raise PermissionError("Bridge channel, owner or reporting flags do not match the installed worker")
    existing = docker("ps", "-a", "--filter", f"name=^{NEW}$", "--format", "{{.Names}}")
    if existing.strip():
        raise FileExistsError(f"Reconcile the existing {NEW} container before rerunning")
    check_health()
    check_control(OLD)

    build(repo, old["Image"])
    docker("run", "--rm", "--network", "none", "--user", config["User"],
           "--workdir", config["WorkingDir"], "--entrypoint", "python", IMAGE,
           "-B", "-c", "from app.main import app")
    if config.get("Hostname") == old["Id"][:12]:
        config["Hostname"] = ""
    config["Image"] = IMAGE
    create_candidate(config, host)
    try:
        docker("stop", OLD)
        docker("start", NEW)
        wait_for_health()
        check_control(NEW)
    except BaseException:
        if inspect(NEW)["State"]["Running"]:
            docker("stop", NEW)
        if not inspect(OLD)["State"]["Running"]:
            docker("start", OLD)
        wait_for_health()
        print("SLACK_SUGGESTIONS_BRIDGE_ROLLED_BACK")
        raise
    print("SLACK_SUGGESTIONS_BRIDGE_LIVE worker_stop=engaged")


if __name__ == "__main__":
    os.umask(0o077)
    fd = os.open("/run/lock/swayz-slack-bridge-rollout.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        main()
