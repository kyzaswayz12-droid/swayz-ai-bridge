import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,REPOSITORY,RELEASE_DOMAIN
from agent.release_decisions import ReleaseDecisions,DOMAIN
from agent.release_owner_handoff import signing_request,verify_handoff
from agent.release_status_reporting import status_message,STATUS_DOMAIN

class HandoffTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store=ReleaseDecisions(Path(folder.name)/"review.sqlite3")
        self.addCleanup(self.store.close)
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        self.key=b"k"*32
        r={"version":1,"repository":REPOSITORY,"commit":"a"*40,
           "previous_commit":"b"*40,"target":"development-agent",
           "artifact_sha256":"c"*64,"artifact_bytes":123,"ci_run_id":99,
           "issued_at":900,"expires_at":1400}
        envelope={"document":r,"signature":self.reviewer.sign(RELEASE_DOMAIN+canonical(r)).hex()}
        self.request=self.store.register(envelope,release_key=self.reviewer.public_key(),host="droplet-2",now=1000)
    def decision(self,value):
        raw=canonical({"request_sha256":self.request["request_sha256"],"decision":value,
            "owner":"UOWNER","channel":"CARM","event_ts":"1000.123","nonce":"d"*32,"timestamp":1000})
        sig=hmac.new(self.key,DOMAIN+raw,hashlib.sha256).hexdigest()
        self.store.decide(raw,sig,key=self.key,owner="UOWNER",channel="CARM",now=1001)
    def handoff(self,now=1002):
        return signing_request(self.store,self.request["request_sha256"],receipt_key=self.key,
            owner="UOWNER",channel="CARM",release_key=self.reviewer.public_key(),now=now)
    def verify(self,handoff,key):
        sig=key.sign(bytes.fromhex(handoff["signing_bytes_hex"])).hex()
        return verify_handoff(handoff,sig,release_key=self.reviewer.public_key(),
            owner_key=self.owner.public_key(),now=1003,host="droplet-2",target="development-agent",current_commit="b"*40)
    def test_independent_owner_signature(self):
        self.decision("approve")
        result=self.verify(self.handoff(),self.owner)
        self.assertEqual(result["admission"]["commit"],"a"*40)
        self.assertFalse(result["execution_authorised"])
    def test_reviewer_cannot_approve(self):
        self.decision("approve")
        with self.assertRaises(PermissionError):
            self.verify(self.handoff(),self.reviewer)
    def test_missing_decision(self):
        with self.assertRaises(PermissionError):
            self.handoff()
    def test_rejected_decision(self):
        self.decision("reject")
        with self.assertRaises(PermissionError):
            self.handoff()
    def test_expired_release(self):
        self.decision("approve")
        with self.assertRaises(PermissionError):
            self.handoff(now=1400)

class StatusTests(unittest.TestCase):
    def setUp(self):
        self.key=Ed25519PrivateKey.generate()
        self.doc={"version":1,"host":"droplet-2","target":"development-agent",
            "release_sha256":"c"*64,"commit":"a"*40,"previous_commit":"b"*40,
            "state":"committed","running_commit":"a"*40,"timestamp":1000,"runtime_verified":True}
    def message(self,now=1001):
        envelope={"document":self.doc,"signature":self.key.sign(STATUS_DOMAIN+canonical(self.doc)).hex()}
        return status_message(envelope,status_key=self.key.public_key(),host="droplet-2",
            target="development-agent",release_sha256="c"*64,commit="a"*40,previous_commit="b"*40,now=now)
    def test_verified_installation(self):
        self.assertIn("Installation verified",self.message())
    def test_unverified_installation(self):
        self.doc["runtime_verified"]=False
        with self.assertRaises(PermissionError):
            self.message()
    def test_verified_rollback(self):
        self.doc.update(state="rolled_back",running_commit="b"*40)
        self.assertIn("Rollback verified",self.message())
    def test_wrong_running_commit(self):
        self.doc["running_commit"]="b"*40
        with self.assertRaises(PermissionError):
            self.message()
    def test_pending_rollback(self):
        self.doc.update(state="rollback_pending",running_commit=None,runtime_verified=False)
        self.assertIn("restoration not confirmed",self.message())
    def test_stale_status(self):
        with self.assertRaises(PermissionError):
            self.message(now=1121)
