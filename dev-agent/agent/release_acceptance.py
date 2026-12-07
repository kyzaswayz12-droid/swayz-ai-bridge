"""Combined offline acceptance pathway. No real stop/start commands supplied."""
from pathlib import Path
from .release_authority import SHA
from .release_health import runtime_health_probe
from .release_database_health import worker_ledgers
from .release_launch_plan import launch_plan
from .release_systemd_adapter import SystemdLifecycleAdapter
from .release_lifecycle import ServiceLifecycle

class CombinedHealth:
    def __init__(self,tx,*,host,target,service_uid,ledger_paths,listener_owner):
        if not callable(listener_owner):
            raise PermissionError("Independent listener ownership check required")
        self.tx=tx
        self.host=host
        self.target=target
        self.uid=service_uid
        self.paths=dict(ledger_paths)
        self.listener_owner=listener_owner

    def __call__(self,target,pid,commit):
        if target!=self.target or type(pid) is not int or pid<=1 or not isinstance(commit,str) or not SHA.fullmatch(commit):
            return False
        try:
            current=self.tx.read(self.tx.current)
            if current["commit"]!=commit:
                return False
            launch_plan(self.tx.generations/commit,host=self.host,target=target,
                        commit=commit,inventory=current["files"])
            if self.listener_owner(target,pid) is not True:
                return False
            if not runtime_health_probe(target,pid,commit):
                return False
            if target=="development-agent":
                results=worker_ledgers(self.paths,service_uid=self.uid)
                if set(results)!={"replay","stop","journal"} or any(
                        result.get("readable") is not True for result in results.values()):
                    return False
            elif self.paths:
                return False
            return self.listener_owner(target,pid) is True and self.tx.read(self.tx.current)==current
        except Exception:
            return False

def build_rehearsal_lifecycle(tx,*,host,target,service_uid,expected_executable,
                              ledger_paths,listener_owner,approved_files,command=None):
    """Only fixtures may inject command doubles. No production lifecycle entrypoint."""
    if not tx.root.name.startswith("arm-fixture-"):
        raise PermissionError("Rehearsal fixture required")
    health=CombinedHealth(tx,host=host,target=target,service_uid=service_uid,
                          ledger_paths=ledger_paths,listener_owner=listener_owner)
    adapter=SystemdLifecycleAdapter(tx,host=host,target=target,service_uid=service_uid,
        expected_executable=expected_executable,health_probe=health,command=command)
    return ServiceLifecycle(tx,host=host,target=target,adapter=adapter,
                            approved_files=approved_files)

def build_host_observer(tx,*,host,target,ledger_paths):
    """Read-only production acceptance observer; no activation capability."""
    from .release_listener import listener_owner
    from .release_execution_environment import execution_environment
    import os
    from .release_observer import observe
    from .release_runtime import verify_runtime
    from .release_authority import digest
    environment=execution_environment(tx,host=host,target=target)
    current=tx.read(tx.current)
    if environment["commit"]!=current["commit"]:
        raise PermissionError("Environment generation changed")
    health=CombinedHealth(tx,host=host,target=target,service_uid=environment["uid"],
                          ledger_paths=ledger_paths,listener_owner=listener_owner)
    evidence=observe(tx,host=host,target=target,service_uid=environment["uid"],
        expected_executable=environment["argv"][0],health_probe=health)
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    commit=verify_runtime(evidence,host=host,target=target,commit=current["commit"],
        manifest_sha256=digest(current["files"]),generation_path=tx.generations/current["commit"],
        service_uid=environment["uid"],boot_id=boot)
    if tx.read(tx.current)!=current:
        raise PermissionError("Generation changed after observation")
    return {"state":"runtime_observed_not_authorised","commit":commit,
            "target":target,"execution_authorised":False}
