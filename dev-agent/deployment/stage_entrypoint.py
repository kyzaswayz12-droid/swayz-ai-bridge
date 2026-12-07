"""Installed at /opt/swayz-arm/stage_entrypoint.py, never in writable staging."""
import json
import os
import stat
import sys
from pathlib import Path

def main():
    root=Path("/opt/swayz-arm")
    for directory in (root,*root.parents,root/"agent"):
        info=directory.stat()
        if directory.resolve()!=directory or not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
            raise PermissionError("Root-controlled staging runtime required")
    # Only the separately installed trusted runtime is imported, never the artifact.
    sys.path.insert(0,str(root))
    from agent.release_stage_service import run
    print(json.dumps(run(),sort_keys=True))

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("ARM_STAGE_FAILED",type(exc).__name__)
        raise SystemExit(1) from None
