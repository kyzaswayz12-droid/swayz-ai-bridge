import hashlib
import json
import pytest
from trading.scenarios import intelligence_economics_release as release


def fixture(tmp):
    root=tmp/"release"
    root.mkdir()
    (root/"module.py").write_text("VALUE = 1\n")
    revision="a"*40
    (root/"RELEASE_SHA").write_text(revision)
    raw=json.dumps(dict(revision=revision,files={"module.py":hashlib.sha256((root/"module.py").read_bytes()).hexdigest()})).encode()
    manifest=root/"RELEASE_MANIFEST.json"
    manifest.write_bytes(raw)
    return root,manifest,revision,hashlib.sha256(raw).hexdigest()


def test_release_manifest_and_content(tmp_path):
    args=fixture(tmp_path)
    r=release.verify(*args,require_root=False)
    assert r["content_verified"] and r["files"]==1
    assert not r["activation_authorized"]
    (args[0]/"module.py").write_text("VALUE = 2")
    with pytest.raises(ValueError,match="file digest mismatch"):
        release.verify(*args,require_root=False)


def test_unexpected_file_and_manifest_tampering(tmp_path):
    args=fixture(tmp_path)
    (args[0]/"extra.py").touch()
    with pytest.raises(ValueError,match="unexpected or missing"):
        release.verify(*args,require_root=False)
    args[1].write_text("{}")
    with pytest.raises(ValueError,match="manifest digest mismatch"):
        release.verify(*args,require_root=False)


def test_symlink_rejected(tmp_path):
    args=fixture(tmp_path)
    f=args[0]/"module.py"
    f.rename(tmp_path/"outside.py")
    f.symlink_to(tmp_path/"outside.py")
    with pytest.raises(ValueError,match="path type"):
        release.verify(*args,require_root=False)
