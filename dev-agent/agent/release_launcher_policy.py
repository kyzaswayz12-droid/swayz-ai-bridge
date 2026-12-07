"""Launcher preflight only. No application execution or privilege transition."""
import hashlib
import os
import stat
from pathlib import Path
from .release_authority import SHA,DIGEST
from .release_staging import allowed_path,MAX_EXPANDED
from .release_runtime import TARGETS

def preflight(folder,*,host,target,commit,inventory,entrypoint,owner_uid=0):
    if TARGETS.get(host)!=target or not isinstance(commit,str) or not SHA.fullmatch(commit):
        raise PermissionError("Invalid launcher target")
    folder=Path(folder)
    if not folder.is_absolute() or folder.name!=commit or folder.resolve()!=folder:
        raise PermissionError("Pinned generation path required")
    if not isinstance(inventory,dict) or not inventory or entrypoint not in inventory:
        raise PermissionError("Reviewed entrypoint and inventory required")
    if any(not allowed_path(p,target) or not isinstance(h,str) or not DIGEST.fullmatch(h)
           for p,h in inventory.items()):
        raise PermissionError("Invalid reviewed inventory")
    total=0
    actual={}
    for directory,dirs,files in os.walk(folder,followlinks=False):
        info=Path(directory).lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner_uid or info.st_mode&0o022:
            raise PermissionError("Unprotected generation directory")
        for name in dirs:
            if (Path(directory)/name).is_symlink():
                raise PermissionError("Generation directory link")
        for name in files:
            path=Path(directory)/name
            relative=path.relative_to(folder).as_posix()
            if relative=="manifest.json":
                continue
            if relative not in inventory:
                raise PermissionError("Unexpected release file")
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as stream:
                info=os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid!=owner_uid
                        or info.st_mode&0o7022 or info.st_nlink!=1
                        or info.st_size>MAX_EXPANDED):
                    raise PermissionError("Unprotected release file")
                total+=info.st_size
                if total>MAX_EXPANDED:
                    raise PermissionError("Release exceeds limits")
                actual[relative]=hashlib.sha256(stream.read(info.st_size+1)).hexdigest()
    if actual!=inventory:
        raise PermissionError("Release inventory mismatch")
    return {"state":"launcher_preflight_passed","commit":commit,"target":target,
            "entrypoint":entrypoint,"execution_authorised":False}
