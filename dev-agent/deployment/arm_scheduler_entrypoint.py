"""Root-installed trusted entrypoint, executed as dedicated nonroot account."""
import json
import sys
from pathlib import Path

def main():
    root=Path("/opt/swayz-arm")
    for path in (root,*root.parents,root/"agent"):
        info=path.stat()
        if path.resolve()!=path or not path.is_dir() or info.st_uid!=0 or info.st_mode&0o022:
            raise PermissionError("Protected runtime required")
    sys.path.insert(0,str(root))
    from agent.release_scheduler import run
    print(json.dumps(run(),sort_keys=True))

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("ARM_SCHEDULER_FAILED",type(exc).__name__)
        raise SystemExit(1) from None
