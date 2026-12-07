import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import Mock,patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,digest,REPOSITORY,RELEASE_DOMAIN,APPROVAL_DOMAIN
from agent.release_staging import WORKFLOW_ID,RELEASE_BRANCH
from agent.release_transaction import ReleaseTransaction

class SimulatedPowerLoss(BaseException):
    pass

class ReleaseTransactionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix="arm-fixture-")
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.tx=ReleaseTransaction(self.root)
        self.old="b"*40
        self.new="a"*40
        self.tx.seed_fixture(self.old,{"agent/example.py":b"old"})
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        self.policy=dict(release_key=self.reviewer.public_key(),owner_key=self.owner.public_key(),
            now=datetime.fromtimestamp(1000,timezone.utc),expected_host="droplet-2",
            target="development-agent",current_commit=self.old)
        self.reader=Mock()
        run={"id":123,"workflow_id":WORKFLOW_ID,"head_sha":self.new,
             "head_branch":RELEASE_BRANCH,"event":"push","status":"completed","conclusion":"success",
             "repository":{"full_name":REPOSITORY},"head_repository":{"full_name":REPOSITORY},"run_attempt":1}
        jobs={"total_count":3,"jobs":[{"name":name,"run_id":123,"run_attempt":1,
              "status":"completed","conclusion":"success"} for name in ("test","development-agent","docker")]}
        self.reader.get_json.side_effect=lambda p:jobs if "/jobs?" in p else run
        self.archive=self.make_archive("agent/example.py",b"new")

    def make_archive(self,name,data):
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,"w") as z:
            z.writestr(name,data)
        return stream.getvalue()

    def envelopes(self,archive):
        r={"version":1,"repository":REPOSITORY,"commit":self.new,"previous_commit":self.old,
           "target":"development-agent","artifact_sha256":hashlib.sha256(archive).hexdigest(),
           "artifact_bytes":len(archive),"ci_run_id":123,"issued_at":900,"expires_at":2000}
        a={"version":1,"release_sha256":digest(r),"host":"droplet-2","target":"development-agent",
           "nonce":"d"*32,"issued_at":950,"expires_at":1100,"action":"install_once"}
        return tuple({"document":doc,"signature":key.sign(domain+canonical(doc)).hex()}
                     for doc,key,domain in ((r,self.reviewer,RELEASE_DOMAIN),(a,self.owner,APPROVAL_DOMAIN)))

    def install(self,validate,archive=None,envelopes=None):
        archive=self.archive if archive is None else archive
        signed=self.envelopes(archive) if envelopes is None else envelopes
        return self.tx.install_fixture(*signed,policy=self.policy,reader=self.reader,archive=archive,validate=validate)

    def active(self):
        return self.tx.read(self.tx.current)["commit"]

    def test_success_retains_prior_generation(self):
        result=self.install(lambda p:(p/"agent/example.py").read_bytes()==b"new")
        self.assertEqual(result["state"],"committed")
        self.assertEqual(self.active(),self.new)
        self.assertEqual((self.tx.generations/self.old/"agent/example.py").read_bytes(),b"old")
        self.assertEqual(self.tx.recover()["state"],"committed")

    def test_validation_failure_rolls_back(self):
        with self.assertRaises(PermissionError):
            self.install(lambda p:False)
        self.assertEqual(self.active(),self.old)
        self.assertEqual(self.tx.recover()["state"],"rolled_back")
        with self.assertRaises(PermissionError):
            self.install(lambda p:True)

    def test_interrupted_switch_recovers_without_replay(self):
        def crash(path):
            raise SimulatedPowerLoss()
        with self.assertRaises(SimulatedPowerLoss):
            self.install(crash)
        self.assertEqual(self.active(),self.new)
        self.assertEqual(self.tx.read(self.tx.journal)["state"],"validation_pending")
        reopened=ReleaseTransaction(self.root)
        self.assertEqual(reopened.recover()["state"],"rolled_back")
        self.assertEqual(self.active(),self.old)
        with self.assertRaises(PermissionError):
            self.install(lambda p:True)

    def test_tampered_archive_never_switches(self):
        signed=self.envelopes(self.archive)
        with self.assertRaises(PermissionError):
            self.install(lambda p:True,archive=self.make_archive("agent/example.py",b"bad"),envelopes=signed)
        self.assertEqual(self.active(),self.old)
        self.assertFalse(self.tx.journal.exists())

    def test_scope_violation_never_switches(self):
        with self.assertRaises(PermissionError):
            self.install(lambda p:True,archive=self.make_archive("agent/trading/live.py",b"pass"))
        self.assertEqual(self.active(),self.old)

    def test_tampered_baseline_blocks_update(self):
        p=self.tx.generations/self.old/"agent/example.py"
        p.chmod(0o600)
        p.write_bytes(b"tampered")
        with self.assertRaises(PermissionError):
            self.install(lambda p:True)
        self.assertEqual(self.active(),self.old)

    def test_tampered_candidate_rolls_back(self):
        def corrupt(folder):
            p=folder/"agent/example.py"
            p.chmod(0o600)
            p.write_bytes(b"bad")
            return True
        with self.assertRaises(PermissionError):
            self.install(corrupt)
        self.assertEqual(self.active(),self.old)

    def test_unrelated_directory_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(PermissionError):
                ReleaseTransaction(folder)

    def lifecycle(self):
        from agent.release_lifecycle import ServiceLifecycle
        adapter=Mock()
        adapter.stop.return_value=True
        adapter.start.return_value=True
        adapter.running_commit.side_effect=[self.old,self.new]
        return ServiceLifecycle(self.tx,host="droplet-2",target="development-agent",
                                adapter=adapter,approved_files=frozenset({"agent/example.py"})),adapter

    def lifecycle_install(self,lifecycle):
        return lifecycle.install(*self.envelopes(self.archive),policy=self.policy,
                                 reader=self.reader,archive=self.archive)

    def test_lifecycle_switch(self):
        lifecycle,adapter=self.lifecycle()
        self.assertEqual(self.lifecycle_install(lifecycle)["state"],"committed")
        adapter.stop.assert_called_once_with("development-agent")
        adapter.start.assert_called_once_with("development-agent",self.tx.generations/self.new)

    def test_lifecycle_wrong_running_commit_restores_previous(self):
        lifecycle,adapter=self.lifecycle()
        adapter.running_commit.side_effect=[self.old,"c"*40,self.old]
        with self.assertRaises(PermissionError):
            self.lifecycle_install(lifecycle)
        self.assertEqual(self.active(),self.old)
        self.assertEqual(self.tx.read(self.tx.journal)["state"],"rolled_back")
        self.assertEqual(adapter.start.call_args_list[-1].args,("development-agent",self.tx.generations/self.old))

    def test_lifecycle_failed_restore_remains_pending(self):
        lifecycle,adapter=self.lifecycle()
        adapter.start.side_effect=[False,False,True]
        adapter.running_commit.side_effect=[self.old,self.old]
        with self.assertRaises(PermissionError):
            self.lifecycle_install(lifecycle)
        self.assertEqual(self.tx.read(self.tx.journal)["state"],"rollback_pending")
        self.assertEqual(lifecycle.recover()["state"],"rolled_back")

    def test_lifecycle_interruption_recovers_service(self):
        lifecycle,adapter=self.lifecycle()
        adapter.start.side_effect=[SimulatedPowerLoss(),True]
        adapter.running_commit.side_effect=[self.old,self.old]
        with self.assertRaises(SimulatedPowerLoss):
            self.lifecycle_install(lifecycle)
        self.assertEqual(lifecycle.recover()["state"],"rolled_back")
        self.assertEqual(self.active(),self.old)

    def test_lifecycle_rejects_unreviewed_inventory(self):
        lifecycle,adapter=self.lifecycle()
        lifecycle.approved_files=frozenset({"agent/other.py"})
        with self.assertRaises(PermissionError):
            self.lifecycle_install(lifecycle)
        adapter.stop.assert_not_called()

    def test_lifecycle_rejects_wrong_baseline(self):
        lifecycle,adapter=self.lifecycle()
        adapter.running_commit.side_effect=["c"*40]
        with self.assertRaises(PermissionError):
            self.lifecycle_install(lifecycle)
        adapter.stop.assert_not_called()
