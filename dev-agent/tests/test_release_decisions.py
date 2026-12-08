import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,REPOSITORY,RELEASE_DOMAIN
from agent.release_decisions import ReleaseDecisions,DOMAIN

class DecisionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store=ReleaseDecisions(Path(folder.name)/"reviews.sqlite3")
        self.addCleanup(self.store.close)
        self.reviewer=Ed25519PrivateKey.generate()
        self.key=b"k"*32
        self.release={"version":1,"repository":REPOSITORY,"commit":"a"*40,
            "previous_commit":"b"*40,"target":"development-agent",
            "artifact_sha256":"c"*64,"artifact_bytes":123,"ci_run_id":99,
            "issued_at":900,"expires_at":1100}
        envelope={"document":self.release,"signature":self.reviewer.sign(
            RELEASE_DOMAIN+canonical(self.release)).hex()}
        self.request=self.store.register(envelope,release_key=self.reviewer.public_key(),
            host="droplet-2",now=1000)
        self.decision={"request_sha256":self.request["request_sha256"],"decision":"approve",
            "owner":"UOWNER","channel":"CARM","event_ts":"1000.123","nonce":"d"*32,"timestamp":1000}

    def decide(self,now=1001,signature=None):
        raw=canonical(self.decision)
        sig=hmac.new(self.key,DOMAIN+raw,hashlib.sha256).hexdigest() if signature is None else signature
        return self.store.decide(raw,sig,key=self.key,owner="UOWNER",channel="CARM",now=now)

    def test_approval_is_not_install_permission(self):
        result=self.decide()
        self.assertEqual(result["state"],"approved_pending_independent_signature")
        self.assertFalse(result["execution_authorised"])

    def test_rejection_is_terminal(self):
        self.decision["decision"]="reject"
        self.assertEqual(self.decide()["state"],"rejected")
        self.decision.update(decision="approve",nonce="e"*32,event_ts="1000.124")
        with self.assertRaises(PermissionError):
            self.decide()

    def test_duplicate(self):
        self.decide()
        with self.assertRaises(PermissionError):
            self.decide()

    def test_wrong_owner(self):
        self.decision["owner"]="UOTHER"
        with self.assertRaises(PermissionError):
            self.decide()

    def test_wrong_channel(self):
        self.decision["channel"]="COTHER"
        with self.assertRaises(PermissionError):
            self.decide()

    def test_invalid_signature(self):
        with self.assertRaises(PermissionError):
            self.decide(signature="0"*64)

    def test_expired_release(self):
        self.decision.update(timestamp=1100,event_ts="1100.123")
        with self.assertRaises(PermissionError):
            self.decide(now=1100)

    def test_unknown_release(self):
        self.decision["request_sha256"]="f"*64
        with self.assertRaises(PermissionError):
            self.decide()

    def test_stale_event(self):
        self.decision["event_ts"]="900.123"
        with self.assertRaises(PermissionError):
            self.decide()
