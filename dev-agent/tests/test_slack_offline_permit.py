"""Exercise the actual stop database and permit lifetime without Docker."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent.emergency_stop import EmergencyStop
from agent.persistent_stop_guard import PersistentStopGuard
from agent.slack_offline_permit import assert_slack_armed, issue_offline_permit


class SlackOfflinePermitTests(unittest.TestCase):
    job = "slack-" + "a" * 24
    manifest = "b" * 64

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.path = str(root / "stop.db")
        self.target = root / (self.job + ".json")
        self.stop = EmergencyStop(self.path)
        self.addCleanup(self.stop.close)
        self.guard = PersistentStopGuard(self.path)
        # Production _permit_path requires a root-owned deployment directory.
        boundary = patch("agent.slack_offline_permit._permit_path",
                         side_effect=lambda job, manifest: self.target.with_name(job + ".json"))
        boundary.start()
        self.addCleanup(boundary.stop)
        identity = patch("agent.slack_offline_permit.os.geteuid", return_value=0)
        identity.start()
        self.addCleanup(identity.stop)
        identity_stat = patch("agent.slack_offline_permit.os.fstat")
        fstat = os.fstat
        # Capture the original before starting the filesystem identity double.
        identity_stat.start().side_effect = lambda fd: self._root_owner(fstat(fd))
        self.addCleanup(identity_stat.stop)

    @staticmethod
    def _root_owner(info):
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size)

    def permit(self):
        return issue_offline_permit(self.path, job_id=self.job, manifest=self.manifest, generation=0)

    def check(self, *, job=None, manifest=None):
        self.guard.require_running(job_id=job or self.job, manifest=manifest or self.manifest, scoped_only=True)

    def test_exact_job_and_manifest_only_and_revoked_on_exit(self):
        with self.permit():
            self.assertTrue(self.stop.is_stopped())
            self.check()
            with self.assertRaises(PermissionError):
                self.guard.require_running()
            with self.assertRaises(PermissionError):
                self.check(job="slack-" + "c" * 24)
            with self.assertRaises(PermissionError):
                self.check(manifest="c" * 64)
            with self.assertRaises(FileExistsError), self.permit():
                self.fail("Concurrent permit overwrote the original")
        with self.assertRaises(PermissionError):
            self.check()

    def test_stop_revokes_active_and_future_permits_from_the_same_generation(self):
        with self.permit():
            self.stop.stop()
            with self.assertRaises(PermissionError):
                self.check()
            with self.assertRaises(PermissionError):
                assert_slack_armed(self.path, 0)
        with self.assertRaises(PermissionError), self.permit():
            self.fail("Revoked dispatcher could issue another permit")

    def test_manual_enable_does_not_grant_scoped_execution(self):
        with self.permit():
            self.stop.enable(owner_authorised=True)
            self.guard.require_running()
            with self.assertRaises(PermissionError):
                self.check()

    def test_expiry_blocks_execution(self):
        with patch("agent.slack_offline_permit.time.time", return_value=1000), self.permit():
            self.check()
            with patch("agent.slack_offline_permit.time.time", return_value=1391):
                with self.assertRaises(PermissionError):
                    self.check()
