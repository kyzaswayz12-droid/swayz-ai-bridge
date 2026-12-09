import importlib.util
import subprocess
import json
import hashlib
from pathlib import Path
import pytest
from trading.scenarios import intelligence_economics_release as release


def test_manifest_builder_uses_pinned_git_blob(tmp_path):
    script=Path(__file__).resolve().parents[1]/"ops/economics-research/build_release_manifest.py"
    spec=importlib.util.spec_from_file_location("manifest_builder",script)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo=tmp_path/"repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),*args])
    git("init")
    (repo/"module.py").write_text("VALUE = 1\n")
    git("add","module.py")
    git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-m","fixture")
    sha=git("rev-parse","HEAD").decode().strip()
    stage=tmp_path/"stage"
    stage.mkdir()
    (stage/"module.py").write_text("VALUE = 2\n")
    with pytest.raises(ValueError,match="Git blob mismatch"):
        mod.generate(repo,stage,sha)
    (stage/"module.py").write_text("VALUE = 1\n")
    r=mod.generate(repo,stage,sha)
    assert r["revision"]==sha and not r["activation_authorized"]
    assert release.verify(stage,stage/"RELEASE_MANIFEST.json",sha,r["manifest_sha256"],require_root=False)["content_verified"]
