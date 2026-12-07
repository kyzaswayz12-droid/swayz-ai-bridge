"""Offline runtime evidence contract; no production command execution.

Evidence must originate from a separately trusted host observer, not the
candidate process or a self-reported health endpoint.
"""
from dataclasses import dataclass
from .release_authority import SHA,DIGEST

TARGETS={"droplet-1":"slack-bridge","droplet-2":"development-agent"}

@dataclass(frozen=True)
class RuntimeEvidence:
    host: str
    target: str
    commit: str
    manifest_sha256: str
    invocation_id: str
    main_pid: int
    uid: int
    process_start_ticks: int
    boot_id: str
    active: bool
    healthy: bool
    generation_path: str

def verify_runtime(evidence,*,host,target,commit,manifest_sha256,generation_path,
                   service_uid,boot_id,previous_invocation=None,minimum_start_ticks=1):
    if not isinstance(evidence,RuntimeEvidence):
        raise PermissionError("Independent runtime evidence required")
    if TARGETS.get(host)!=target or not SHA.fullmatch(commit) or not DIGEST.fullmatch(manifest_sha256):
        raise PermissionError("Invalid expected release identity")
    if type(service_uid) is not int or service_uid<=0:
        raise PermissionError("Nonroot service identity required")
    import re
    if (evidence.host!=host or evidence.target!=target or evidence.commit!=commit
            or evidence.manifest_sha256!=manifest_sha256
            or evidence.generation_path!=str(generation_path)
            or type(evidence.uid) is not int or evidence.uid!=service_uid
            or type(evidence.main_pid) is not int or evidence.main_pid<=1
            or type(evidence.process_start_ticks) is not int
            or evidence.process_start_ticks<minimum_start_ticks
            or evidence.boot_id!=boot_id
            or not isinstance(boot_id,str) or not re.fullmatch(r"[a-f0-9-]{36}",boot_id)
            or not isinstance(evidence.invocation_id,str)
            or not re.fullmatch(r"[a-f0-9]{32}",evidence.invocation_id)
            or evidence.invocation_id=="0"*32
            or evidence.invocation_id==previous_invocation
            or evidence.active is not True or evidence.healthy is not True):
        raise PermissionError("Runtime identity or health not verified")
    return commit
