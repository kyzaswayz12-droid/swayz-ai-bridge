"""Generate a manifest only after matching staged regular files to pinned Git blobs.

Run from a trusted checkout, never from the unverified staged release. Does not
create an approval marker or install anything. Git provenance is operator-owned.
"""
import argparse
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath


def generate(repo,root,revision):
    if not re.fullmatch(r"[0-9a-f]{40}",revision):
        raise ValueError("full pinned SHA required")
    root=Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid staging directory")
    result=subprocess.check_output(["git","-C",str(repo),"ls-tree","-rz",revision])
    files={}
    for item in result.split(b"\0"):
        if not item:
            continue
        header,name=item.split(b"\t",1)
        mode,kind,blob=header.decode().split()
        name=name.decode("utf-8")
        rel=PurePosixPath(name)
        if mode not in ("100644","100755") or kind!="blob" or rel.is_absolute() or ".." in rel.parts or name in ("RELEASE_SHA","RELEASE_MANIFEST.json"):
            raise ValueError("unsupported release tree entry: "+name)
        p=root.joinpath(*rel.parts)
        if not stat.S_ISREG(p.lstat().st_mode) or any(q.is_symlink() for q in p.parents if q!=root.parent):
            raise ValueError("nonregular staged file: "+name)
        data=p.read_bytes()
        h=hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
        if h!=blob:
            raise ValueError("staged Git blob mismatch: "+name)
        files[name]=hashlib.sha256(data).hexdigest()
    actual={p.relative_to(root).as_posix() for p in root.rglob("*") if not p.is_dir() or p.is_symlink()}
    if actual!=set(files):
        raise ValueError("unexpected or missing staged paths")
    manifest=json.dumps(dict(revision=revision,files=files),sort_keys=True,separators=(",",":")).encode()
    with (root/"RELEASE_MANIFEST.json").open("xb") as f:
        f.write(manifest)
    with (root/"RELEASE_SHA").open("x") as f:
        f.write(revision+"\n")
    return dict(revision=revision,manifest_sha256=hashlib.sha256(manifest).hexdigest(),files=len(files),activation_authorized=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("repository",type=Path)
    p.add_argument("staged_release",type=Path)
    p.add_argument("revision")
    a=p.parse_args()
    print(json.dumps(generate(a.repository,a.staged_release,a.revision)))


if __name__=="__main__":
    main()
