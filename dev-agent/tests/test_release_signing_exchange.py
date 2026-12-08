import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,REPOSITORY,RELEASE_DOMAIN
from agent.release_decisions import ReleaseDecisions,DOMAIN
from agent.release_signing_exchange import SigningExchange
from agent.release_notification_outbox import NotificationOutbox

class ExchangeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.store=ReleaseDecisions(root/"review.db")
        self.addCleanup(self.store.close)
        self.box=NotificationOutbox(root/"notify.db",channel="CARM")
        self.addCleanup(self.box.close)
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        doc={"version":1,"repository":REPOSITORY,"commit":"a"*40,
             "previous_commit":"b"*40,"target":"development-agent","artifact_sha256":"c"*64,
             "artifact_bytes":123,"ci_run_id":99,"issued_at":900,"expires_at":1400}
        release={"document":doc,"signature":self.reviewer.sign(RELEASE_DOMAIN+canonical(doc)).hex()}
        self.review=self.store.register(release,release_key=self.reviewer.public_key(),host="droplet-2",now=1000)
        self.ref=self.review["request_sha256"]
        self.box.queue_review(self.review,release,release_key=self.reviewer.public_key(),now=1000)
        self.key=b"k"*32
        self.issue_policy=dict(receipt_key=self.key,owner="UOWNER",channel="CARM",
                               release_key=self.reviewer.public_key(),now=1002)
        self.verify_policy=dict(release_key=self.reviewer.public_key(),owner_key=self.owner.public_key(),
                                now=1003,host="droplet-2",target="development-agent",current_commit="b"*40)
        self.exchange=SigningExchange(self.store)

    def approve(self):
        raw=canonical({"request_sha256":self.ref,"decision":"approve","owner":"UOWNER",
             "channel":"CARM","event_ts":"1000.123","nonce":"d"*32,"timestamp":1000})
        self.store.decide(raw,hmac.new(self.key,DOMAIN+raw,hashlib.sha256).hexdigest(),
                          key=self.key,owner="UOWNER",channel="CARM",now=1001)

    def test_end_to_end(self):
        sent=[]
        self.assertEqual(self.box.deliver_one(lambda c,m:sent.append(m) or True,now=1000)["state"],"sent")
        self.assertIn(self.ref,sent[0])
        self.approve()
        package=self.exchange.issue(self.ref,**self.issue_policy)
        self.assertEqual(package,self.exchange.issue(self.ref,**self.issue_policy))
        sig=self.owner.sign(bytes.fromhex(package["signing_bytes_hex"])).hex()
        result=self.exchange.submit(self.ref,sig,**self.verify_policy)
        self.assertEqual(result["state"],"signature_verified_not_installed")
        self.assertFalse(result["execution_authorised"])
        with self.assertRaises(PermissionError):
            self.exchange.submit(self.ref,sig,**self.verify_policy)

    def test_missing_approval(self):
        with self.assertRaises(PermissionError):
            self.exchange.issue(self.ref,**self.issue_policy)

    def test_wrong_signature(self):
        self.approve()
        package=self.exchange.issue(self.ref,**self.issue_policy)
        sig=self.reviewer.sign(bytes.fromhex(package["signing_bytes_hex"])).hex()
        with self.assertRaises(PermissionError):
            self.exchange.submit(self.ref,sig,**self.verify_policy)
