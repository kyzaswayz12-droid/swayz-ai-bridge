import copy
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import (
    canonical,digest,verify_admission,ReleaseAdmission,RELEASE_DOMAIN,APPROVAL_DOMAIN,REPOSITORY)

class ReleaseAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        self.now=datetime.fromtimestamp(1000,timezone.utc)
        self.release={"version":1,"repository":REPOSITORY,"commit":"a"*40,
            "previous_commit":"b"*40,"target":"development-agent","artifact_sha256":"c"*64,
            "artifact_bytes":1024,"ci_run_id":123,"issued_at":900,"expires_at":2000}
        self.approval={"version":1,"release_sha256":digest(self.release),"host":"droplet-2",
            "target":"development-agent","nonce":"d"*32,"issued_at":950,"expires_at":1100,
            "action":"install_once"}
        self.policy=dict(release_key=self.reviewer.public_key(),owner_key=self.owner.public_key(),
            now=self.now,expected_host="droplet-2",target="development-agent",current_commit="b"*40)

    def sign(self,document,key,domain):
        return {"document":document,"signature":key.sign(domain+canonical(document)).hex()}

    def envelopes(self,release=None,approval=None):
        return (self.sign(self.release if release is None else release,self.reviewer,RELEASE_DOMAIN),
                self.sign(self.approval if approval is None else approval,self.owner,APPROVAL_DOMAIN))

    def test_valid_release_is_not_execution_authority(self):
        result=verify_admission(*self.envelopes(),**self.policy)
        self.assertEqual(result["state"],"verified_not_installed")
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(result["commit"],"a"*40)

    def test_modified_artifact_is_rejected(self):
        release,approval=self.envelopes()
        release=copy.deepcopy(release)
        release["document"]["artifact_sha256"]="f"*64
        with self.assertRaises(PermissionError):
            verify_admission(release,approval,**self.policy)

    def test_wrong_authority_and_key_reuse(self):
        release,approval=self.envelopes()
        for keys in ({"release_key":self.owner.public_key()},{"owner_key":self.reviewer.public_key()}):
            with self.assertRaises(PermissionError):
                verify_admission(release,approval,**{**self.policy,**keys})

    def test_wrong_scope_and_expiry(self):
        for change in ({"expected_host":"droplet-1"},{"target":"slack-bridge"},
                       {"current_commit":"f"*40},{"now":datetime.fromtimestamp(1101,timezone.utc)}):
            with self.subTest(change=change),self.assertRaises(PermissionError):
                verify_admission(*self.envelopes(),**{**self.policy,**change})

    def test_new_signed_release_requires_new_approval(self):
        revised={**self.release,"commit":"e"*40}
        with self.assertRaises(PermissionError):
            verify_admission(*self.envelopes(release=revised),**self.policy)

    def test_arbitrary_command_and_trading_target_rejected(self):
        with self.assertRaises(ValueError):
            verify_admission(*self.envelopes(approval={**self.approval,"command":"echo arbitrary"}),**self.policy)
        release={**self.release,"target":"trading"}
        approval={**self.approval,"target":"trading","release_sha256":digest(release)}
        with self.assertRaises(PermissionError):
            verify_admission(*self.envelopes(release,approval),**{**self.policy,"target":"trading"})

    def test_claim_survives_restart_and_new_nonce_cannot_reuse_release(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"claims.db"
            db=ReleaseAdmission(path)
            try:
                db.claim(*self.envelopes(),**self.policy)
            finally:
                db.close()
            db=ReleaseAdmission(path)
            try:
                for approval in (self.approval,{**self.approval,"nonce":"e"*32}):
                    with self.assertRaises(PermissionError):
                        db.claim(*self.envelopes(approval=approval),**self.policy)
                self.assertEqual(db.db.execute("SELECT COUNT(*) FROM release_claims").fetchone()[0],1)
            finally:
                db.close()
