import hashlib
import io
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import Mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,digest,RELEASE_DOMAIN,APPROVAL_DOMAIN,REPOSITORY
from agent.release_staging import stage_release,verify_ci,WORKFLOW_ID,RELEASE_BRANCH

class ReleaseStagingTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.stage=self.root/"stage"
        self.stage.mkdir(mode=0o700)
        self.artifact=self.root/"release.zip"
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        self.policy=dict(release_key=self.reviewer.public_key(),owner_key=self.owner.public_key(),
            now=datetime.fromtimestamp(1000,timezone.utc),expected_host="droplet-2",
            target="development-agent",current_commit="b"*40)
        self.run={"id":123,"workflow_id":WORKFLOW_ID,"head_sha":"a"*40,
            "head_branch":RELEASE_BRANCH,"event":"push","status":"completed","conclusion":"success",
            "repository":{"full_name":REPOSITORY},"head_repository":{"full_name":REPOSITORY},"run_attempt":1}
        self.jobs={"total_count":3,"jobs":[{"name":name,"run_id":123,"run_attempt":1,
             "status":"completed","conclusion":"success"} for name in ("test","development-agent","docker")]}
        self.reader=Mock()
        self.reader.get_json.side_effect=lambda p:self.jobs if "/jobs?" in p else self.run

    def archive(self,entries):
        with zipfile.ZipFile(self.artifact,"w",compression=zipfile.ZIP_DEFLATED) as z:
            for name,content in entries:
                z.writestr(name,content)

    def envelopes(self):
        data=self.artifact.read_bytes()
        release={"version":1,"repository":REPOSITORY,"commit":"a"*40,"previous_commit":"b"*40,
            "target":"development-agent","artifact_sha256":hashlib.sha256(data).hexdigest(),
            "artifact_bytes":len(data),"ci_run_id":123,"issued_at":900,"expires_at":2000}
        approval={"version":1,"release_sha256":digest(release),"host":"droplet-2",
            "target":"development-agent","nonce":"d"*32,"issued_at":950,"expires_at":1100,
            "action":"install_once"}
        return tuple({"document":d,"signature":k.sign(domain+canonical(d)).hex()}
            for d,k,domain in ((release,self.reviewer,RELEASE_DOMAIN),(approval,self.owner,APPROVAL_DOMAIN)))

    def staging(self,envelopes=None):
        return stage_release(*(self.envelopes() if envelopes is None else envelopes),
            policy=self.policy,reader=self.reader,artifact=self.artifact,staging_root=self.stage)

    def test_valid_staging_no_execution_and_no_overwrite(self):
        self.archive([("agent/example.py",b"print('not executed')")])
        result=self.staging()
        self.assertEqual(result["state"],"staged_not_installed")
        self.assertFalse(result["execution_authorised"])
        path=Path(result["staging_path"])/"agent/example.py"
        self.assertEqual(path.read_bytes(),b"print('not executed')")
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        with self.assertRaises(FileExistsError):
            self.staging()

    def test_invalid_ci_blocks_before_staging(self):
        self.archive([("agent/example.py",b"pass")])
        original=dict(self.run)
        for change in ({"head_sha":"f"*40},{"event":"pull_request"},{"conclusion":"failure"},
                       {"workflow_id":99},{"head_branch":"unapproved"}):
            self.run={**original,**change}
            with self.subTest(change=change),self.assertRaises(PermissionError):
                self.staging()
        self.assertEqual(list(self.stage.iterdir()),[])

    def test_missing_or_stale_job(self):
        self.archive([("agent/example.py",b"pass")])
        self.jobs["jobs"][0]["run_attempt"]=2
        with self.assertRaises(PermissionError):
            self.staging()
        self.jobs["jobs"].pop()
        self.jobs["total_count"]=2
        with self.assertRaises(PermissionError):
            self.staging()

    def test_digest_tampering(self):
        self.archive([("agent/example.py",b"pass")])
        signed=self.envelopes()
        self.archive([("agent/example.py",b"evil")])
        with self.assertRaises(PermissionError):
            self.staging(signed)

    def test_traversal_and_out_of_scope(self):
        for name in ("../escape.py","/tmp/escape.py","agent/../../escape.py",
                     "agent/trading/run.py","deployment/install.py","agent/.secret.py","app/main.py"):
            self.archive([(name,b"pass")])
            with self.subTest(name=name),self.assertRaises(PermissionError):
                self.staging()
        self.assertEqual(list(self.stage.iterdir()),[])

    def test_symlink_and_case_collision(self):
        link=zipfile.ZipInfo("agent/link.py")
        link.create_system=3
        link.external_attr=(stat.S_IFLNK|0o777)<<16
        self.archive([(link,b"/etc/passwd")])
        with self.assertRaises(PermissionError):
            self.staging()
        self.archive([("agent/Example.py",b"pass"),("agent/example.py",b"pass")])
        with self.assertRaises(PermissionError):
            self.staging()

    def test_private_staging_required(self):
        self.archive([("agent/example.py",b"pass")])
        self.stage.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.staging()
