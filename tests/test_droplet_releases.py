import copy
import datetime
import json
import os
from pathlib import Path
import subprocess
import time

import pytest
from ops import droplet_releases as release

BASE = "a" * 40
SHA = "b" * 40
MERGE = "c" * 40
TREE = "d" * 40


def fixture_api(monkeypatch):
    now = int(time.time())
    pr = {
        "number": 17, "merged": True, "merged_at": datetime.datetime.fromtimestamp(now - 2, datetime.timezone.utc).isoformat(),
        "merged_by": {"id": release.OWNER_ID}, "merge_commit_sha": MERGE,
        "base": {"repo": {"id": release.REPO_ID}, "ref": "ops/swayz-release-bridge"},
        "head": {"repo": {"id": release.REPO_ID}, "ref": "ops/swayz-stage-bridge", "sha": SHA}}
    merge = {"parents": [{"sha": BASE}, {"sha": SHA}], "tree": {"sha": TREE}}
    def api(path):
        if path.startswith("pulls?"):
            return [copy.deepcopy(pr)]
        return {"pulls/17": pr, "git/commits/" + MERGE: merge, "git/commits/" + SHA: {"tree": {"sha": TREE}}}[path]
    monkeypatch.setattr(release, "api", api)
    monkeypatch.setattr(release, "ref", lambda *args: MERGE)
    return pr, merge, now


def test_approved_release_requires_exact_owner_merge_after_local_test(monkeypatch):
    pr, merge, now = fixture_api(monkeypatch)
    def approve():
        return release.approval("bridge", SHA, {"release": BASE}, now - 10)
    assert approve()["sha"] == SHA
    assert release.approval("bridge", SHA, {"release": BASE}, now) is None
    pr["merged_by"]["id"] = 1
    assert approve() is None
    pr["merged_by"]["id"] = release.OWNER_ID
    pr["head"]["repo"]["id"] = 1
    assert approve() is None
    pr["head"]["repo"]["id"] = release.REPO_ID
    assert not release.approval("learner", SHA, {"release": BASE}, now - 10)
    merge["tree"]["sha"] = BASE
    with pytest.raises(release.Refused):
        approve()
    merge["tree"]["sha"] = TREE
    merge["parents"].pop()
    with pytest.raises(release.Refused):
        approve()


def test_update_waits_for_approval_and_recovers_interruption(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "STATE", tmp_path)
    monkeypatch.setattr(release, "TEST_STATE", tmp_path)
    (tmp_path / "result-bridge.json").write_text(json.dumps({"sha": SHA, "result": "PASSED (48 test cases)"}))
    state = {"sha": BASE, "release": BASE}
    calls = []
    monkeypatch.setattr(release, "approval", lambda *a: None)
    monkeypatch.setattr(release, "apply", lambda *a: calls.append("applied"))
    release.update("bridge", state)
    release.update("bridge", state)
    assert "READY" in state["message"] and not calls
    tx = {"sha": SHA, "release": MERGE, "pr": 17}
    monkeypatch.setattr(release, "approval", lambda *a: tx)
    monkeypatch.setattr(release, "ref", lambda role, kind: SHA if kind == "stage" else MERGE)
    monkeypatch.setattr(release, "prepare", lambda *a: tx)
    def interrupted(role, transaction):
        assert json.loads(release.statefile(role).read_text())["transaction"] == tx
        raise KeyboardInterrupt()
    monkeypatch.setattr(release, "apply", interrupted)
    with pytest.raises(KeyboardInterrupt):
        release.update("bridge", state)
    monkeypatch.setattr(release, "rollback", lambda *a: calls.append("restored"))
    state = json.loads(release.statefile("bridge").read_text())
    release.update("bridge", state)
    assert calls == ["restored"] and state["sha"] == BASE and state["release"] == MERGE
    assert state["blocked"] == SHA and state["transaction"] is None


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="requires hosted Ubuntu with Docker and systemd")
@pytest.mark.parametrize("role", ["bridge", "learner"])
def test_hosted_ubuntu_live_update_and_rollback(role):
    script = Path(__file__).resolve().parents[1] / "ops" / "ci_droplet_release_check.py"
    subprocess.run(["sudo", "-n", "/usr/bin/python3", "-IB", str(script), role], timeout=360, check=True)
