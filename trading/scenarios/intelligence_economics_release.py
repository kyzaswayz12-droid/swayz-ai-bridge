"""Verify a staged release against a separately trusted manifest digest.

The manifest must be generated from the pinned Git tree on a trusted staging
host, not from arbitrary deployed contents. No signature or Git trust inferred.
"""
import hashlib
import json
import re
import stat
from pathlib import Path, PurePosixPath

HEX=re.compile(r"[0-9a-f]{64}")
SHA=re.compile(r"[0-9a-f]{40}")
MAX_FILES=10000
MAX_BYTES=256*1024*1024


def verify(root,manifest_path,expected_revision,expected_digest,require_root=True):
    root=Path(root)
    manifest_path=Path(manifest_path)
    if not SHA.fullmatch(expected_revision) or not HEX.fullmatch(expected_digest):
        raise ValueError("invalid trusted release identifiers")
    def trusted(p, directory=False):
        s=p.lstat()
        if not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)):
            raise ValueError("unexpected release path type")
        if require_root and (s.st_uid!=0 or s.st_mode & 0o022):
            raise ValueError("untrusted release permissions")
        return s
    trusted(root,True)
    trusted(manifest_path)
    if manifest_path.stat().st_size>2*1024*1024:
        raise ValueError("manifest too large")
    raw=manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected_digest:
        raise ValueError("manifest digest mismatch")
    m=json.loads(raw)
    if m["revision"]!=expected_revision or not isinstance(m["files"],dict):
        raise ValueError("manifest revision mismatch")
    files=m["files"]
    if not files or len(files)>MAX_FILES:
        raise ValueError("invalid manifest file count")
    total=0
    for name,h in files.items():
        p=PurePosixPath(name)
        if p.is_absolute() or ".." in p.parts or str(p)!=name or name in ("RELEASE_SHA","RELEASE_MANIFEST.json") or not HEX.fullmatch(h):
            raise ValueError("invalid manifest path or digest")
        target=root.joinpath(*p.parts)
        for parent in target.parents:
            if parent==root:
                break
            trusted(parent,True)
        s=trusted(target)
        total+=s.st_size
        if total>MAX_BYTES:
            raise ValueError("release size limit")
        with target.open("rb") as f:
            actual=hashlib.file_digest(f,"sha256").hexdigest()
        if actual!=h:
            raise ValueError("release file digest mismatch: "+name)
    seen=set()
    for p in root.rglob("*"):
        if p.is_dir() and not p.is_symlink():
            trusted(p,True)
            continue
        trusted(p)
        seen.add(p.relative_to(root).as_posix())
    if seen!=set(files)|{"RELEASE_SHA","RELEASE_MANIFEST.json"}:
        raise ValueError("unexpected or missing release files")
    if (root/"RELEASE_SHA").read_text().strip()!=expected_revision:
        raise ValueError("release marker mismatch")
    return dict(revision=expected_revision,manifest_sha256=expected_digest,files=len(files),bytes=total,
        content_verified=True,git_origin_independently_verified=False,activation_authorized=False)
