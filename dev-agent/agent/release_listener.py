"""Kernel listener ownership observation, read-only, fixed endpoints.

Conservative: reject wildcard, IPv6 or duplicate listeners on the port.
Requires the observer and process to share the host network namespace.
"""
import os
import re
import socket
from pathlib import Path
from .release_observer import proc_identity

ENDPOINTS={"development-agent":("10.106.0.3",8443),
           "slack-bridge":("127.0.0.1",18080)}

def listener_inode(tcp,tcp6,host,port):
    address=socket.inet_aton(host)[::-1].hex().upper()
    expected=address+":"+format(port,"04X")
    matches=[]
    for family,table in ((4,tcp),(6,tcp6)):
        for line in table.splitlines()[1:]:
            fields=line.split()
            if len(fields)<10:
                raise PermissionError("Invalid kernel TCP table")
            local=fields[1].upper()
            if fields[3]!="0A" or local.rsplit(":",1)[-1]!=format(port,"04X"):
                continue
            if family!=4 or local!=expected or not re.fullmatch(r"[1-9][0-9]*",fields[9]):
                raise PermissionError("Unexpected listener on protected port")
            matches.append(fields[9])
    if len(matches)!=1:
        raise PermissionError("Unique listener required")
    return matches[0]

def read_table(path):
    with path.open("r",encoding="ascii") as f:
        data=f.read(4*1024*1024+1)
    if len(data)>4*1024*1024:
        raise PermissionError("TCP table too large")
    return data

def socket_fds(pid):
    root=Path("/proc")/str(pid)/"fd"
    found=set()
    for i,entry in enumerate(root.iterdir()):
        if i>=4096:
            raise PermissionError("Too many process descriptors")
        try:
            link=os.readlink(entry)
        except FileNotFoundError:
            continue
        match=re.fullmatch(r"socket:\[([1-9][0-9]*)\]",link)
        if match:
            found.add(match.group(1))
    return found

def listener_owner(target,pid):
    if os.geteuid()!=0 or target not in ENDPOINTS or type(pid) is not int or pid<=1:
        return False
    try:
        root=Path("/proc")/str(pid)
        ns=os.readlink(root/"ns/net")
        if ns!=os.readlink("/proc/self/ns/net"):
            return False
        first=proc_identity(pid)
        host,port=ENDPOINTS[target]
        def snapshot():
            return listener_inode(read_table(root/"net/tcp"),read_table(root/"net/tcp6"),host,port)
        inode=snapshot()
        if inode not in socket_fds(pid):
            return False
        return (snapshot()==inode and inode in socket_fds(pid)
                and proc_identity(pid)==first and os.readlink(root/"ns/net")==ns)
    except (OSError,ValueError,PermissionError,IndexError):
        return False
