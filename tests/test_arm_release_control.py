import hashlib
import hmac
import json
import unittest
from app.arm_release_control import decision_receipt,DOMAIN

class ArmIngressTests(unittest.TestCase):
    def setUp(self):
        self.payload={"type":"event_callback","team_id":"TWORK","event":{
            "type":"message","user":"UOWNER","channel":"CARM","ts":"1000.123",
            "text":"swayz release approve "+"a"*64}}
        self.policy=dict(slack_secret="fixture-secret",owner="UOWNER",channel="CARM",
                         team="TWORK",key=b"k"*32,now=1001,enabled=True)

    def receipt(self,signature=None):
        body=json.dumps(self.payload).encode()
        sig="v0="+hmac.new(b"fixture-secret",b"v0:1000:"+body,hashlib.sha256).hexdigest()
        return decision_receipt(body,"1000",sig if signature is None else signature,**self.policy)

    def test_authenticated_receipt(self):
        raw,sig=self.receipt()
        self.assertEqual(json.loads(raw)["decision"],"approve")
        self.assertEqual(sig,hmac.new(self.policy["key"],DOMAIN+raw,hashlib.sha256).hexdigest())

    def test_disabled(self):
        self.policy["enabled"]=False
        with self.assertRaises(PermissionError):
            self.receipt()

    def test_bad_signature(self):
        with self.assertRaises(PermissionError):
            self.receipt("v0="+"0"*64)

    def test_wrong_workspace(self):
        self.payload["team_id"]="TOTHER"
        with self.assertRaises(PermissionError):
            self.receipt()

    def test_wrong_identity(self):
        for field,value in (("user","UOTHER"),("channel","COTHER"),("bot_id","B123"),("subtype","message_changed")):
            with self.subTest(field=field):
                old=self.payload["event"].copy()
                self.payload["event"][field]=value
                with self.assertRaises(PermissionError):
                    self.receipt()
                self.payload["event"]=old

    def test_stale_event(self):
        self.payload["event"]["ts"]="900.123"
        with self.assertRaises(PermissionError):
            self.receipt()

    def test_exact_command(self):
        self.payload["event"]["text"]+=" extra"
        with self.assertRaises(PermissionError):
            self.receipt()

    def test_retry_nonce_stable(self):
        first=json.loads(self.receipt()[0])
        self.policy["now"]=1002
        second=json.loads(self.receipt()[0])
        self.assertEqual(first["nonce"],second["nonce"])
