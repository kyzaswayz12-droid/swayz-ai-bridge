import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from agent.release_passkey import PasskeyApprovals

class PasskeyTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.verify=Mock(return_value=True)
        self.store=PasskeyApprovals(Path(folder.name)/"passkey.db",
            origin="https://owner.example.com",rp_id="owner.example.com",
            credential_id=b"fixture-id",public_key=b"fixture-public",verifier=self.verify)
        self.addCleanup(self.store.close)
        self.ref="a"*64
        p=patch("agent.release_passkey.review_package",return_value={
            "request_sha256":self.ref,"release_sha256":"b"*64,"host":"droplet-2",
            "target":"development-agent","commit":"c"*40,"previous_commit":"d"*40,
            "approval_expires_at":1300})
        p.start()
        self.addCleanup(p.stop)
    def issue(self):
        return self.store.issue({},now=1000)
    def accept(self,options,now=1001,ref=None):
        return self.store.accept(options["challenge"],{"id":"fixture"},expected_request=ref or self.ref,now=now)
    def test_verified_not_installed(self):
        options=self.issue()
        result=self.accept(options)
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(result["binding"]["request_sha256"],self.ref)
        self.assertTrue(self.verify.call_args.kwargs["require_user_verification"])
    def test_replay(self):
        options=self.issue()
        self.accept(options)
        with self.assertRaises(PermissionError):
            self.accept(options)
        self.verify.assert_called_once()
    def test_expired(self):
        with self.assertRaises(PermissionError):
            self.accept(self.issue(),now=1120)
        self.verify.assert_not_called()
    def test_wrong_release(self):
        with self.assertRaises(PermissionError):
            self.accept(self.issue(),ref="f"*64)
        self.verify.assert_not_called()
    def test_failed_assertion_consumed(self):
        options=self.issue()
        self.verify.return_value=False
        with self.assertRaises(PermissionError):
            self.accept(options)
        self.verify.return_value=True
        with self.assertRaises(PermissionError):
            self.accept(options)
    def test_new_challenge_invalidates_previous(self):
        old=self.issue()
        new=self.issue()
        with self.assertRaises(PermissionError):
            self.accept(old)
        self.accept(new)
    def test_already_approved(self):
        self.accept(self.issue())
        with self.assertRaises(PermissionError):
            self.issue()
