import hashlib
import json
import tempfile
import unittest
from pathlib import Path
import cbor2
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import hashes
from agent.release_webauthn import WebAuthnVerifier
from agent.release_passkey import b64

class WebAuthnCryptoTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.private=ec.generate_private_key(ec.SECP256R1())
        p=self.private.public_key().public_numbers()
        self.public=cbor2.dumps({1:2,3:-7,-1:1,-2:p.x.to_bytes(32,"big"),-3:p.y.to_bytes(32,"big")})
        self.id=b"owner-fixture"
        self.challenge=b"c"*32
        self.rp="owner.example.com"
        self.origin="https://"+self.rp
        self.verifier=WebAuthnVerifier(Path(temp.name)/"counter.db",credential_id=self.id,
            public_key=self.public,initial_count=0)
        self.addCleanup(self.verifier.close)
    def assertion(self,count=1,flags=5,origin=None,challenge=None,rp=None):
        client=json.dumps({"type":"webauthn.get","challenge":b64(challenge or self.challenge),
                           "origin":origin or self.origin,"crossOrigin":False},separators=(",",":")).encode()
        auth=hashlib.sha256((rp or self.rp).encode()).digest()+bytes([flags])+count.to_bytes(4,"big")
        signature=self.private.sign(auth+hashlib.sha256(client).digest(),ec.ECDSA(hashes.SHA256()))
        return {"id":b64(self.id),"rawId":b64(self.id),"type":"public-key","response":{
            "clientDataJSON":b64(client),"authenticatorData":b64(auth),"signature":b64(signature),"userHandle":None}}
    def verify(self,assertion):
        return self.verifier(assertion=assertion,expected_challenge=self.challenge,
            expected_origin=self.origin,expected_rp_id=self.rp,credential_id=self.id,
            credential_public_key=self.public,require_user_verification=True)
    def test_real_signature_and_counter(self):
        self.assertTrue(self.verify(self.assertion()))
        self.assertTrue(self.verify(self.assertion(count=2)))
        with self.assertRaises(Exception):
            self.verify(self.assertion(count=1))
    def test_wrong_origin(self):
        with self.assertRaises(Exception):
            self.verify(self.assertion(origin="https://other.example.com"))
    def test_wrong_rp(self):
        with self.assertRaises(Exception):
            self.verify(self.assertion(rp="other.example.com"))
    def test_wrong_challenge(self):
        with self.assertRaises(Exception):
            self.verify(self.assertion(challenge=b"x"*32))
    def test_missing_uv(self):
        with self.assertRaises(Exception):
            self.verify(self.assertion(flags=1))
    def test_invalid_signature(self):
        a=self.assertion()
        a["response"]["signature"]=b64(b"x"*64)
        with self.assertRaises(Exception):
            self.verify(a)
    def test_synced_policy(self):
        with self.assertRaises(PermissionError):
            self.verify(self.assertion(flags=29))
