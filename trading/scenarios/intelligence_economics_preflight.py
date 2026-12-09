"""Read-only economics host preflight; never creates approvals or state."""
import argparse
import json
import shutil
import subprocess
from contextlib import closing
from pathlib import Path
from . import intelligence_preflight as common
from . import intelligence_economics_worker as worker
from . import intelligence_economics_release as integrity


def report(release,revision,manifest_digest):
    checks={}
    try:
        checks["release"]=integrity.verify(release,release/"RELEASE_MANIFEST.json",revision,manifest_digest)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        checks["release"]=dict(content_verified=False,error=str(exc))
    checks["research"]=common.inspect_db(worker.RESEARCH,{"intelligence_inputs":("seq","observed_at","payload","digest"),"fast_capture_fault":("id","reason")})
    checks["source"]=common.inspect_db(worker.SOURCE,{"marks":("at","venue","book","volume")})
    checks["host"]=common.host()
    paths=[worker.RESEARCH,worker.SOURCE,worker.STATE/"archive.sqlite"]
    checks["paths_distinct"]=len({p.resolve() for p in paths})==3 and not any(a.exists() and b.exists() and a.samefile(b) for i,a in enumerate(paths) for b in paths[i+1:])
    checks["activation_markers"]=[n for n in ("approved-archive","approved-manifest-sha256","STOP") if (worker.CONFIG/n).exists()]
    checks["state_exists"]=worker.STATE.exists()
    checks["fault_present"]=any((worker.STATE/n).exists() for n in ("FAULT","IN_FLIGHT"))
    try:
        with closing(worker.readonly(worker.RESEARCH)) as r:
            checks["upstream_fault"]=bool(r.execute("SELECT 1 FROM fast_capture_fault WHERE id=1").fetchone())
    except Exception:
        checks["upstream_fault"]=None
    try:
        units=release/"ops/economics-research"
        cmd=[shutil.which("systemd-analyze") or "systemd-analyze","verify",str(units/"swayz-economics-archive.service"),str(units/"swayz-economics-archive.timer")]
        p=subprocess.run(cmd,capture_output=True,text=True,timeout=30)
        checks["units"]=dict(passed=p.returncode==0,diagnostics=p.stderr[-4000:])
    except (OSError,subprocess.TimeoutExpired):
        checks["units"]=dict(passed=False)
    h=checks["host"]
    checks["resources_screen_passed"]=bool(h["available_memory_bytes"] is not None and h["available_memory_bytes"]>=1024**3 and h["disk_free_bytes"]>=worker.MIN_FREE_BYTES+worker.MAX_DB_BYTES and h["cpu_count"] and h["cpu_count"]>=2)
    ready=(checks["release"]["content_verified"] and all(checks[k]["state"]=="schema_compatible" for k in ("research","source")) and checks["paths_distinct"] and not checks["activation_markers"] and not checks["fault_present"] and not checks["state_exists"] and checks["upstream_fault"] is False and checks["units"]["passed"] and checks["resources_screen_passed"])
    return dict(state="preflight_checks_passed" if ready else "preflight_blocked",checks=checks,
        activation_authorized=False,host_capacity_verified=False,service_liveness_verified=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("release",type=Path)
    p.add_argument("revision")
    p.add_argument("manifest_digest")
    a=p.parse_args()
    print(json.dumps(report(a.release,a.revision,a.manifest_digest),indent=2,allow_nan=False))


if __name__=="__main__":
    main()
