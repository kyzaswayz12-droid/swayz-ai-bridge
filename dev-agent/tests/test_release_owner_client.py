import copy
import unittest
from unittest.mock import Mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from agent.release_authority import canonical,digest,REPOSITORY,RELEASE_DOMAIN,APPROVAL_DOMAIN
from agent.release_owner_client import review_package,confirm_and_sign

class OwnerClientTests(unittest.TestCase):
    def setUp(self):
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
        r={"version":1,"repository":REPOSITORY,"commit":"a"*40,"previous_commit":"b"*40,
           "target":"development-agent","artifact_sha256":"c"*64,"artifact_bytes":123,
           "ci_run_id":99,"issued_at":900,"expires_at":1400}
        review={"host":"droplet-2","target":r["target"],"commit":r["commit"],
           "previous_commit":r["previous_commit"],"release_sha256":digest(r),
           "artifact_sha256":r["artifact_sha256"],"ci_run_id":99,"expires_at":1400,
           "execution_authorised":False}
        d={"version":1,"release_sha256":digest(r),"host":"droplet-2","target":r["target"],
           "nonce":"d"*32,"issued_at":1000,"expires_at":1300,"action":"install_once"}
        self.package={"request_sha256":digest(review),"release":{"document":r,
            "signature":self.reviewer.sign(RELEASE_DOMAIN+canonical(r)).hex()},
            "document":d,"signing_bytes_hex":(APPROVAL_DOMAIN+canonical(d)).hex(),
            "execution_authorised":False}
        self.policy=dict(release_key=self.reviewer.public_key(),expected_request=digest(review),
            expected_host="droplet-2",expected_target="development-agent",
            expected_current_commit="b"*40,now=1001)
    def test_review_and_sign(self):
        self.assertEqual(review_package(self.package,**self.policy)["commit"],"a"*40)
        result=confirm_and_sign(self.package,confirmed_request=self.policy["expected_request"],
            signer=self.owner.sign,owner_key=self.owner.public_key(),**self.policy)
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(len(result["signature"]),128)
    def test_wrong_confirmation(self):
        signer=Mock()
        with self.assertRaises(PermissionError):
            confirm_and_sign(self.package,confirmed_request="0"*64,signer=signer,
                owner_key=self.owner.public_key(),**self.policy)
        signer.assert_not_called()
    def test_substituted_bytes(self):
        self.package["signing_bytes_hex"]="00"
        with self.assertRaises(PermissionError):
            review_package(self.package,**self.policy)
    def test_wrong_review(self):
        self.policy["expected_request"]="0"*64
        with self.assertRaises(PermissionError):
            review_package(self.package,**self.policy)
    def test_expiry(self):
        self.policy["now"]=1300
        with self.assertRaises(PermissionError):
            review_package(self.package,**self.policy)
    def test_wrong_baseline(self):
        self.policy["expected_current_commit"]="f"*40
        with self.assertRaises(PermissionError):
            review_package(self.package,**self.policy)
