"""Protected application environment validation. Does not execute applications.

Production activation requires ARM6 host acceptance, a reviewed mount layout
and explicit approval. No private keys are read by this module.
"""
import os
import stat
from pathlib import Path
from .release_launch_plan import launch_plan
from .release_runtime import TARGETS

RUNTIME=Path("/opt/swayz-arm/runtime")
ACCOUNTS={"development-agent":"swayzarmworker","slack-bridge":"swayzarmbridge"}

def protected_path(path,*,directory=False):
    path=Path(path)
    if not path.is_absolute() or path.resolve()!=path:
        raise PermissionError("Non-symlink protected path required")
    for parent in (path,*path.parents):
        info=parent.stat()
        if info.st_uid!=0 or info.st_mode&0o022:
            raise PermissionError("Root-controlled runtime ancestry required")
        if parent!=path and not stat.S_ISDIR(info.st_mode):
            raise PermissionError("Invalid runtime ancestry")
    info=path.stat()
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise PermissionError("Protected directory required")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_mode&0o7000:
        raise PermissionError("Protected regular runtime file required")
    return path

def execution_environment(tx,*,host,target):
    if os.geteuid()!=0 or TARGETS.get(host)!=target:
        raise PermissionError("Protected runtime policy required")
    import pwd
    account=pwd.getpwnam(ACCOUNTS[target])
    if account.pw_uid<=0 or account.pw_gid<=0:
        raise PermissionError("Nonroot application account required")
    # Refuse supplementary privileged groups, including Docker.
    groups=os.getgrouplist(account.pw_name,account.pw_gid)
    if set(groups)!={account.pw_gid}:
        raise PermissionError("Dedicated application group required")
    runtime=protected_path(RUNTIME/target,directory=True)
    interpreter=protected_path(runtime/"bin/python")
    bootstrap=protected_path(runtime/"bootstrap.py")
    current=tx.read(tx.current)
    folder=tx.generations/current["commit"]
    tx.verify_generation(current["commit"],current["files"])
    plan=launch_plan(folder,host=host,target=target,commit=current["commit"],inventory=current["files"])
    return {"state":"environment_preflight_passed","target":target,"commit":current["commit"],
            "uid":account.pw_uid,"gid":account.pw_gid,
            "argv":[str(interpreter),"-I","-B",str(bootstrap)],
            "generation":str(folder),"module":plan["module"],
            "requires_mount_isolation":True,"execution_authorised":False}
