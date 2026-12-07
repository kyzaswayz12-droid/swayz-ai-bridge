import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from agent.release_launcher_policy import preflight

class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder=Path(temporary.name)/("a"*40)
        self.folder.mkdir(mode=0o700)
        (self.folder/"agent").mkdir(mode=0o700)
        self.file=self.folder/"agent/example.py"
        self.file.write_bytes(b"pass")
        self.policy=dict(host="droplet-2",target="development-agent",commit="a"*40,
            inventory={"agent/example.py":hashlib.sha256(b"pass").hexdigest()},
            entrypoint="agent/example.py",owner_uid=os.geteuid())

    def test_preflight_never_authorises_execution(self):
        self.assertFalse(preflight(self.folder,**self.policy)["execution_authorised"])

    def test_tampered_file(self):
        self.file.write_bytes(b"changed")
        with self.assertRaises(PermissionError):
            preflight(self.folder,**self.policy)

    def test_extra_file(self):
        (self.folder/"agent/extra.py").write_bytes(b"pass")
        with self.assertRaises(PermissionError):
            preflight(self.folder,**self.policy)

    def test_symlink(self):
        self.file.unlink()
        self.file.symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            preflight(self.folder,**self.policy)

    def test_wrong_target(self):
        self.policy["target"]="slack-bridge"
        with self.assertRaises(PermissionError):
            preflight(self.folder,**self.policy)

    def test_writable_file(self):
        self.file.chmod(0o666)
        with self.assertRaises(PermissionError):
            preflight(self.folder,**self.policy)
