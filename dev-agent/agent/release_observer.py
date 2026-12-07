"""Read-only host observation. No restart, shell or candidate imports.

Unit names are proposed dedicated ARM units, not assertions about installed
production units. Missing units or unverified process evidence fail closed.
"""
import os
import re
import stat
import subprocess
from pathlib import Path
from .release_runtime import RuntimeEvidence,TARGETS
from .release_authority import SHA,digest

UNITS={"development-agent":"swayz-arm-development.service",
       "slack-bridge":"swayz-arm-bridge.service"}
PROPERTIES=("Id","ActiveState","SubState","MainPID","InvocationID","ControlGroup")
SYSTEMCTL="/usr/bin/systemctl"

def read_properties(target):
    if target not in UNITS:
        raise PermissionError("Unapproved unit")
    result=subprocess.run([SYSTEMCTL,"show","--no-pager",
        "--property="+",".join(PROPERTIES),"--",UNITS[target]],
        capture_output=True,text=True,timeout=10,check=True,
        env={"PATH":"/usr/bin:/bin","LANG":"C","LC_ALL":"C"})
    if len(result.stdout)>8192:
        raise PermissionError("Oversized unit evidence")
    values={}
    for line in result.stdout.splitlines():
        key,sep,value=line.partition("=")
        if not sep or key not in PROPERTIES or key in values:
            raise PermissionError("Ambiguous unit evidence")
        values[key]=value
    if set(values)!=set(PROPERTIES) or values["Id"]!=UNITS[target]:
        raise PermissionError("Unexpected unit identity")
    return values

def proc_identity(pid):
    if type(pid) is not int or pid<=1:
        raise PermissionError("Invalid process")
    root=Path("/proc")/str(pid)
    raw=(root/"stat").read_text()
    fields=raw[raw.rfind(")")+2:].split()
    start=int(fields[19])
    status=(root/"status").read_text()
    uids=[line.split()[1:] for line in status.splitlines() if line.startswith("Uid:")]
    if len(uids)!=1 or len(uids[0])!=4 or len(set(uids[0]))!=1:
        raise PermissionError("Ambiguous process UID")
    groups=(root/"cgroup").read_text().splitlines()
    unified=[line[3:] for line in groups if line.startswith("0::")]
    if len(unified)!=1:
        raise PermissionError("Unified service cgroup required")
    return (start,int(uids[0][0]),unified[0],os.readlink(root/"cwd"),
            os.readlink(root/"exe"))

def observe(tx,*,host,target,service_uid,health_probe,expected_executable):
    """Collect kernel and systemd evidence; health_probe must be trusted.

    cwd and executable checks alone do not prove loaded Python module bytes.
    A separately accepted fixed launcher is required before live activation.
    """
    if os.geteuid()!=0 or TARGETS.get(host)!=target or service_uid<=0:
        raise PermissionError("Protected observer policy required")
    current=tx.read(tx.current)
    commit=current["commit"]
    if not SHA.fullmatch(commit):
        raise PermissionError("Invalid generation")
    folder=tx.generations/commit
    tx.verify_generation(commit,current["files"])
    first=read_properties(target)
    if first["ActiveState"]!="active" or first["SubState"]!="running":
        raise PermissionError("Service is not running")
    pid=int(first["MainPID"])
    identity=proc_identity(pid)
    start,uid,group,cwd,exe=identity
    if (uid!=service_uid or group!=first["ControlGroup"]
            or not group.endswith("/"+UNITS[target]) or cwd!=str(folder)
            or exe!=expected_executable):
        raise PermissionError("Kernel process identity mismatch")
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    healthy=health_probe(target,pid,commit) is True
    if read_properties(target)!=first or proc_identity(pid)!=identity:
        raise PermissionError("Process changed during observation")
    if Path("/proc/sys/kernel/random/boot_id").read_text().strip()!=boot:
        raise PermissionError("Boot changed during observation")
    if tx.read(tx.current)!=current:
        raise PermissionError("Generation changed during observation")
    tx.verify_generation(commit,current["files"])
    return RuntimeEvidence(host,target,commit,digest(current["files"]),
        first["InvocationID"],pid,uid,start,boot,True,healthy,str(folder))
