"""Service lifecycle contract for ARM3. No live command adapter is enabled.

The trusted runtime adapter (ARM4) must attest the actual running generation,
not merely the systemd active flag. The transaction owns the journal and
rollback; the lifecycle owns the stop/start and identity checks.
"""
from .release_authority import SHA
from .release_transaction import archive_files

TARGETS={"droplet-1":"slack-bridge","droplet-2":"development-agent"}


class ServiceLifecycle:
    def __init__(self,tx,*,host,target,adapter,approved_files):
        if TARGETS.get(host)!=target:
            raise PermissionError("Unapproved host/target")
        if not approved_files or not isinstance(approved_files,frozenset):
            raise PermissionError("Explicit reviewed file inventory required")
        self.tx=tx
        self.target=target
        self.host=host
        self.adapter=adapter
        self.approved_files=approved_files

    def activate(self,folder):
        commit=folder.name
        if not SHA.fullmatch(commit) or folder!=self.tx.generations/commit:
            raise PermissionError("Unexpected generation path")
        current=self.tx.read(self.tx.current)
        if current["commit"]!=commit:
            raise PermissionError("Generation pointer mismatch")
        self.tx.verify_generation(commit,current["files"])
        if not set(current["files"])<=self.approved_files:
            raise PermissionError("Generation outside reviewed inventory")
        # Adapter is supplied by trusted application code, not release input.
        if self.adapter.stop(self.target) is not True:
            return False
        if self.adapter.start(self.target,folder) is not True:
            return False
        return self.adapter.running_commit(self.target)==commit

    def install(self,release,approval,*,policy,reader,archive):
        from .release_authority import verify_admission
        if policy["target"]!=self.target or policy["expected_host"]!=self.host:
            raise PermissionError("Lifecycle policy mismatch")
        admission=verify_admission(release,approval,**policy)
        files=archive_files(archive,admission)
        old=self.tx.read(self.tx.current)
        # Exact inventory: additions and deletions require separately reviewed policy.
        if set(files)!=self.approved_files or set(old["files"])!=self.approved_files:
            raise PermissionError("Release inventory mismatch")
        if self.adapter.running_commit(self.target)!=old["commit"]:
            raise PermissionError("Running baseline not verified")
        return self.tx._install(release,approval,policy=policy,reader=reader,
                                archive=archive,validate=self.activate,
                                restore_service=self.activate)

    def recover(self):
        return self.tx.recover(restore_service=self.activate)
