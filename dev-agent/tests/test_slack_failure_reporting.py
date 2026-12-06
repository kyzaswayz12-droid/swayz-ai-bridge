"""Exercise the worker status and bridge together with local-only transports."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

from agent import slack_provider_status as status
from agent.http_transport import provider_transport
from agent.slack_provider_dispatch import ProviderCommandFailure, ProviderDispatch
from agent.worker_control_service import WorkerControlService
from deployment import swayz_dispatch_slack_provider as dispatcher

# The bridge and worker ship separately. Import both for this contract test.
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]):
    from app.completion_reporting import register_slack_job, report_due_jobs
    from app.core import Store
    from app.remote_control_client import RemoteControlClient


class SlackFailureReportingTests(unittest.TestCase):
    def test_simulated_claude_rate_limit_reaches_the_original_thread_once(self):
        store = Store()
        self.addCleanup(store.close)
        job = register_slack_job(store, "C1", "1000.2", "1000.1")
        approval = ProviderDispatch(job, "fixture", "a" * 64, 1100)
        key = b"x" * 32
        opener = Mock()
        opener.open.side_effect = HTTPError("https://example.invalid", 429, "private body", {}, None)

        # Feed the actual transport's sanitized exception through the same
        # subprocess boundary used by the supervised dispatcher.
        def fake_worker(*args, **kwargs):
            try:
                provider_transport("anthropic", {}, "dummy", opener=opener)
            except RuntimeError as exc:
                raise subprocess.CalledProcessError(1, ["fixture"], stderr=f"RuntimeError: {exc}\n") from None
            self.fail("Expected a simulated provider failure")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            claims = root / "claims"
            claims.mkdir(mode=0o700)
            policy = dict(approval_db="fixture", control_auth_key="key", owner="U1", channel="C1",
                          image_digest="image", armed_at=0)
            def protected_json(path):
                if path == dispatcher.CONFIG:
                    return {"approved_image_digests": ["image"]}
                return json.loads(path.read_text())

            service = WorkerControlService(str(root / "replay"), str(root / "stop"), str(root / "journal"), key)
            self.addCleanup(service.close)
            service.approvals = Mock()
            service.approvals.contains.side_effect = lambda value: value == job
            certificate = root / "ca.pem"
            certificate.write_text("fixture")
            client = RemoteControlClient(key=key, ca_file=certificate)
            def control_response(url, *, content, headers):
                result = service.handle(content, headers["X-Swayz-Signature"])
                response = Mock()
                response.json.return_value = result
                return response
            key_file = Mock()
            key_file.read_bytes.return_value = key
            real_stat, real_fstat = Path.stat, os.fstat
            def owned_by_root(info):
                return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size)

            # Replace deployment paths and ownership only for these temporary fixtures.
            with (patch.object(status, "_status_path", side_effect=lambda value: root / (value + ".json")),
                  patch.object(dispatcher, "CLAIMS", claims),
                  patch.object(dispatcher, "read_policy", return_value=policy),
                  patch.object(dispatcher, "protected_json", side_effect=protected_json),
                  patch.object(dispatcher, "trusted_root_file", return_value=key_file),
                  patch.object(dispatcher, "find_approval", return_value=approval),
                  patch.object(os, "geteuid", return_value=0),
                  patch.object(Path, "stat", lambda p, **kw: owned_by_root(real_stat(p, **kw))),
                  patch.object(os, "fstat", lambda fd: owned_by_root(real_fstat(fd))),
                  patch.object(dispatcher, "run_provider", side_effect=lambda *a, **kw:
                               dispatcher.provider_command(["fixture", "--execute-paid"], "", timeout=1)),
                  patch.object(subprocess, "run", side_effect=fake_worker)):
                with self.assertRaises(ProviderCommandFailure):
                    dispatcher.main()
                # A second poll cannot repeat the claimed job, even if selected again.
                with self.assertRaises(FileExistsError):
                    dispatcher.main()
                post = AsyncMock(return_value=True)
                with patch("app.remote_control_client.httpx.Client") as http:
                    http.return_value.__enter__.return_value.post.side_effect = control_response
                    asyncio.run(report_due_jobs(store, "C1", client, post, 1000))
                    asyncio.run(report_due_jobs(store, "C1", client, post, 1015))
            opener.open.assert_called_once()
            post.assert_awaited_once_with("C1", "1000.1", f"Job {job}: GPT–Claude provider run failed. "
                                          "Stage: Claude. Code: http_429.")

    def test_legacy_and_unrecognized_subprocess_errors(self):
        for stage, stderr, code in [
            ("provider_worker", "RuntimeError: Provider HTTP status 503", "http_503"),
            ("grant", "PermissionError: Invalid signed stop proof", "stop_proof_rejected"),
            ("provider_worker", "SensitiveMarkerError: private text", "process_failed"),
        ]:
            with self.subTest(code=code):
                failure = dispatcher.command_failure(stage, stderr)
                self.assertEqual((failure.stage, failure.code), (stage, code))

    def test_optional_detail_does_not_hide_a_legacy_failure_or_expose_raw_text(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "job.json"
            job, state = "slack-" + "b" * 24, "provider_dispatch_failed"
            real_fstat = os.fstat
            def root_stat(fd):
                info = real_fstat(fd)
                return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size)
            with patch.object(status, "_status_path", return_value=path), patch.object(os, "fstat", root_stat):
                status.publish_failure(job, state)
                self.assertEqual(json.loads(path.read_text()), state)
                self.assertIsNone(status.read_failure_detail(job, state))
                path.with_suffix(".detail.json").write_text('{"stage":"grant","code":"private text"}')
                self.assertIsNone(status.read_failure_detail(job, state))
                self.assertEqual(status.read_failure(job), state)

    def test_provider_specific_timeout_reporting(self):
        for vendor, stage in (("openai", "openai"), ("anthropic", "claude")):
            for label, code in (("timeout", "timeout"), ("network error", "network_error")):
                with self.subTest(vendor=vendor, label=label):
                    failure = dispatcher.command_failure("provider_worker", f"RuntimeError: Provider {label} ({vendor})")
                    self.assertEqual((failure.stage, failure.code), (stage, code))
                    self.assertTrue(status.valid_detail("provider_dispatch_failed", {"stage": stage, "code": code}))
