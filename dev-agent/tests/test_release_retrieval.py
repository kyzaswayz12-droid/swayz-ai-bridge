import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import Mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,digest,REPOSITORY,RELEASE_DOMAIN,APPROVAL_DOMAIN
from agent.release_retrieval import build_archive,git_blob_sha,retrieve_and_stage
from agent.release_staging import WORKFLOW_ID,RELEASE_BRANCH

class RetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.root.chmod(0o700)
        self.commit="a"*40
        self.tree="b"*40
        self.data=b"pass\n"
        self.blob=git_blob_sha(self.data)
        self.entry={"path":"dev-agent/agent/example.py","sha":self.blob,
                    "size":len(self.data),"mode":"100644","type":"blob"}
        self.responses={
            "/git/commits/"+self.commit:{"sha":self.commit,"tree":{"sha":self.tree}},
            "/git/trees/"+self.tree+"?recursive=1":{"sha":self.tree,"truncated":False,"tree":[self.entry]},
            "/git/blobs/"+self.blob:{"sha":self.blob,"size":len(self.data),"encoding":"base64",
                                     "content":base64.b64encode(self.data).decode()},
            "/actions/runs/123":{"id":123,"workflow_id":WORKFLOW_ID,"head_sha":self.commit,
                "head_branch":RELEASE_BRANCH,"event":"push","status":"completed","conclusion":"success",
                "repository":{"full_name":REPOSITORY},"head_repository":{"full_name":REPOSITORY},"run_attempt":1},
            "/actions/runs/123/jobs?per_page=100":{"total_count":3,"jobs":[
                {"name":n,"run_id":123,"run_attempt":1,"status":"completed","conclusion":"success"}
                for n in ("test","development-agent","docker")]}
        }
        self.reader=Mock()
        self.reader.get_json.side_effect=self.responses.__getitem__
        self.review=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        self.policy=dict(release_key=self.review.public_key(),owner_key=self.owner.public_key(),
            now=datetime.fromtimestamp(1000,timezone.utc),expected_host="droplet-2",
            target="development-agent",current_commit="c"*40)

    def sign(self):
        archive=build_archive(self.reader,self.commit,"development-agent")
        r={"version":1,"repository":REPOSITORY,"commit":self.commit,"previous_commit":"c"*40,
           "target":"development-agent","artifact_sha256":hashlib.sha256(archive).hexdigest(),
           "artifact_bytes":len(archive),"ci_run_id":123,"issued_at":900,"expires_at":2000}
        a={"version":1,"release_sha256":digest(r),"host":"droplet-2","target":"development-agent",
           "nonce":"d"*32,"issued_at":950,"expires_at":1100,"action":"install_once"}
        return tuple({"document":d,"signature":k.sign(domain+canonical(d)).hex()}
                     for d,k,domain in ((r,self.review,RELEASE_DOMAIN),(a,self.owner,APPROVAL_DOMAIN)))

    def stage(self,signed):
        return retrieve_and_stage(*signed,policy=self.policy,reader=self.reader,staging_root=self.root)

    def test_exact_retrieval_staging_and_replay(self):
        signed=self.sign()
        result=self.stage(signed)
        self.assertEqual(result["state"],"staged_not_installed")
        self.assertFalse(result["execution_authorised"])
        self.assertEqual((Path(result["staging_path"])/"agent/example.py").read_bytes(),self.data)
        with self.assertRaises(FileExistsError):
            self.stage(signed)

    def test_bad_ci_prevents_source_retrieval(self):
        signed=self.sign()
        self.reader.reset_mock()
        self.responses["/actions/runs/123"]["conclusion"]="failure"
        with self.assertRaises(PermissionError):
            self.stage(signed)
        self.assertEqual([c.args[0] for c in self.reader.get_json.call_args_list],["/actions/runs/123"])
        self.assertEqual(list(self.root.iterdir()),[])

    def test_tampered_blob_fails(self):
        signed=self.sign()
        self.responses["/git/blobs/"+self.blob]["content"]=base64.b64encode(b"evil!").decode()
        with self.assertRaises(PermissionError):
            self.stage(signed)
        self.assertEqual(list(self.root.iterdir()),[])

    def test_truncated_tree_fails(self):
        signed=self.sign()
        self.responses["/git/trees/"+self.tree+"?recursive=1"]["truncated"]=True
        with self.assertRaises(PermissionError):
            self.stage(signed)

    def test_symlink_tree_entry_fails(self):
        signed=self.sign()
        self.entry["mode"]="120000"
        with self.assertRaises(PermissionError):
            self.stage(signed)

    def test_deterministic_archive_and_excluded_paths(self):
        before=build_archive(self.reader,self.commit,"development-agent")
        self.responses["/git/trees/"+self.tree+"?recursive=1"]["tree"].extend([
            {**self.entry,"path":"dev-agent/deployment/install.py"},
            {**self.entry,"path":"dev-agent/agent/trading/run.py"}])
        self.assertEqual(before,build_archive(self.reader,self.commit,"development-agent"))
