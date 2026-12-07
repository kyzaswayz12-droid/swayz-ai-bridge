"""Connect ARM3 lifecycle to independent runtime observation.

Live commands remain disabled pending a reviewed launcher, unit sandbox and
host acceptance. Only a trusted injected rehearsal command is usable today.
"""
from pathlib import Path
from .release_observer import UNITS,observe,read_properties,SYSTEMCTL
from .release_runtime import TARGETS,verify_runtime
from .release_authority import digest

class SystemdLifecycleAdapter:
    def __init__(self,tx,*,host,target,service_uid,expected_executable,health_probe,command=None):
        if TARGETS.get(host)!=target or type(service_uid) is not int or service_uid<=0:
            raise PermissionError("Invalid runtime policy")
        if not callable(health_probe):
            raise PermissionError("Independent health probe required")
        self.tx=tx
        self.host=host
        self.target=target
        self.uid=service_uid
        self.executable=expected_executable
        self.health_probe=health_probe
        self.command=command
        self.prior_invocation=None
        self.prior_boot=None
        self.pending=False

    def _target(self,target):
        if target!=self.target or target not in UNITS:
            raise PermissionError("Unapproved lifecycle target")

    def _command(self,verb):
        if self.command is None:
            raise PermissionError("Live service commands disabled")
        if verb not in ("stop","start"):
            raise PermissionError("Unapproved operation")
        return self.command((SYSTEMCTL,verb,"--",UNITS[self.target])) is True

    def stop(self,target):
        self._target(target)
        props=read_properties(target)
        self.prior_invocation=props["InvocationID"]
        self.prior_boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.pending=True
        if not self._command("stop"):
            return False
        stopped=read_properties(target)
        return stopped["ActiveState"]=="inactive" and stopped["MainPID"]=="0"

    def start(self,target,folder):
        self._target(target)
        current=self.tx.read(self.tx.current)
        if folder!=self.tx.generations/current["commit"] or not self.pending:
            raise PermissionError("Unexpected generation or missing stop")
        self.tx.verify_generation(current["commit"],current["files"])
        return self._command("start")

    def running_commit(self,target):
        self._target(target)
        current=self.tx.read(self.tx.current)
        evidence=observe(self.tx,host=self.host,target=self.target,
            service_uid=self.uid,health_probe=self.health_probe,
            expected_executable=self.executable)
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if self.pending and boot!=self.prior_boot:
            raise PermissionError("Boot changed during service switch")
        result=verify_runtime(evidence,host=self.host,target=self.target,
            commit=current["commit"],manifest_sha256=digest(current["files"]),
            generation_path=self.tx.generations/current["commit"],service_uid=self.uid,
            boot_id=boot,previous_invocation=self.prior_invocation if self.pending else None)
        self.pending=False
        return result
