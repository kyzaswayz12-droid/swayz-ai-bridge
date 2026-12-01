"""Check delivery recovery and, on the CI runner, the real disposable containers."""
import io
import json
import os
import shutil
import tarfile

import pytest

from ops import droplet_project_tests as project


def archive(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as output:
        for name, content in files.items():
            entry = tarfile.TarInfo("candidate/tests/" + name)
            data = content.encode()
            entry.size = len(data)
            output.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def test_pending_delivery_is_retried_without_rerunning_code(tmp_path, monkeypatch):
    sha = "a" * 40
    monkeypatch.setattr(project, "STATE", tmp_path)
    monkeypatch.setattr(project, "BASE", tmp_path)
    (tmp_path / "image").write_text("sha256:" + "b" * 64)
    monkeypatch.setattr(project, "head", lambda role: sha)
    runs = []
    def test_revision(*args):
        runs.append(args)
        return "PASSED (1 test case)"
    monkeypatch.setattr(project, "test_revision", test_revision)
    def offline(message):
        raise OSError("offline")
    monkeypatch.setattr(project, "notify", offline)
    with pytest.raises(OSError):
        project.tick("bridge")
    receipt = tmp_path / "result-bridge.json"
    assert json.loads(receipt.read_text())["sent"] is False
    messages = []
    monkeypatch.setattr(project, "notify", messages.append)
    project.tick("bridge")
    project.tick("bridge")
    assert json.loads(receipt.read_text())["sent"] is True
    assert len(messages) == len(runs) == 1
    assert sha in messages[0]


@pytest.mark.parametrize("role", project.ROLES)
def test_health_reporter_identifies_each_role(role, monkeypatch):
    monkeypatch.setattr(project, "run", lambda *a: "{ argv[]=/usr/bin/python3 -IB /opt/swayz-health/report.py publish " + role + " ; }")
    assert project.role_on_host() == role


def test_unknown_health_reporter_is_rejected(monkeypatch):
    monkeypatch.setattr(project, "run", lambda *a: "")
    with pytest.raises(ValueError):
        project.role_on_host()


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true" or not shutil.which("docker"),
                    reason="requires Docker on the GitHub-hosted CI machine")
@pytest.mark.parametrize("role", project.ROLES)
def test_real_staging_container(role, tmp_path, monkeypatch):
    monkeypatch.setattr(project, "STATE", tmp_path)
    image = project.build_image(role)
    baselines = {
        "bridge": ("fb65fd244d350cf6fdb088b0d05e65614c4c4534", 48),
        "learner": ("5a8dde55e407261f45dc53529c6a547872967312", 19),
    }
    baseline, baseline_cases = baselines[role]
    assert project.test_revision(role, baseline, image) == f"PASSED ({baseline_cases} test cases)"
    files = {"test_on_droplet_probe.py": (
        "import os, socket\nfrom pathlib import Path\n"
        "def test_project_environment():\n"
        "    assert os.getuid() == 65534\n"
        "    assert set(socket.if_nameindex()) == {(1, 'lo')}\n"
        "    assert not Path('/var/run/docker.sock').exists()\n"
        "    assert os.statvfs('/').f_flag & os.ST_RDONLY\n"
        "    assert Path('/candidate.tgz').is_file()\n") }
    if role == "learner":
        for name in ("test_continuous_scenarios.py", "test_staged_promotion.py"):
            files[name] = "def test_base():\n    assert True\n"
    sha = "c" * 40
    monkeypatch.setattr(project, "fetch", lambda url, limit: archive(files))
    cases = 3 if role == "learner" else 1
    assert project.test_revision(role, sha, image) == f"PASSED ({cases} test cases)"
    files["test_on_droplet_probe.py"] = "def test_sample_failure():\n    assert False\n"
    assert "test_sample_failure" in project.test_revision(role, "d" * 40, image)
    assert not (tmp_path / ("d" * 40 + ".tgz")).exists()
    assert (tmp_path / (sha + ".tgz")).is_file()
