"""Offline integration checks for the Slack dispatcher and pinned Git context."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deployment import swayz_dispatch_slack_provider as dispatcher
from deployment.swayz_prepare_reviewed_provider_job import reviewed_patch
from agent.slack_provider_dispatch import ProviderDispatch


class DevelopmentDispatcherTests(unittest.TestCase):
    def test_context_prioritises_relevant_code_when_all_sources_do_not_fit(self):
        profile = {
            "source_files": ["large_helper.py", "label.py"],
            "editable_files": ["large_helper.py", "label.py", "tests/test_label.py"],
        }
        baseline = {
            "large_helper.py": b"# unrelated\n" * 400,
            "label.py": b"def normalize_label(value):\n    return value\n",
        }
        approval = SimpleNamespace(task="Fix normalize_label to trim whitespace", receipt_sha256="b" * 64)
        context = dispatcher.select_development_context(approval, profile, 7, baseline)
        self.assertEqual(set(context["source_files"]), {"label.py"})
        self.assertEqual(context["editable_files"], ["label.py", "tests/test_label.py"])

    def test_full_review_patch_applies_to_the_pinned_bytes(self):
        baseline = {"label.py": b"def normalize_label(value):\r\n    return value"}
        changes = {
            "label.py": b"def normalize_label(value):\r\n    return value.strip()\r\n",
            "tests/test_label.py": b"# Regression test\n",
            "tests/__init__.py": b"",
        }
        patch = reviewed_patch(baseline, changes)
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for name, contents in baseline.items():
                (repo / name).write_bytes(contents)
            subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], input=patch.encode(),
                           check=True, cwd=repo)
            for name, contents in changes.items():
                self.assertEqual((repo / name).read_bytes(), contents)

    def test_review_patch_never_truncates_or_reports_a_noop(self):
        with self.assertRaises(ValueError):
            reviewed_patch({"label.py": b"old\n"}, {"label.py": b"x" * 4000})
        with self.assertRaises(ValueError):
            reviewed_patch({"label.py": b"old\n"}, {"label.py": b"old\n"})

    def test_pinned_revision_supplies_the_context_and_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            git = ["git", "-C", str(repo)]
            subprocess.check_call([*git, "init", "-q"])
            tracked = repo / "risk.py"
            tracked.write_text("limit = 5\n")
            subprocess.check_call([*git, "add", "risk.py"])
            subprocess.check_call([*git, "-c", "user.name=Test", "-c", "user.email=test@example.test",
                                   "commit", "-qm", "Pinned source"])
            revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            tracked.write_text("limit = 123\n")
            profile = {
                "repository": str(repo), "base_sha": revision,
                "source_files": ["risk.py"], "baseline_files": ["risk.py"],
                "editable_files": ["tests/test_risk.py"],
            }
            dispatcher.validate_development_policy(profile)
            policy = {"development": profile, "stop_generation": 7}
            approval = SimpleNamespace(task="Add a limit regression test", receipt_sha256="b" * 64)
            real_stat = Path.stat

            def deployment_stat(path, *args, **kwargs):
                info = real_stat(path, *args, **kwargs)
                return SimpleNamespace(st_uid=0, st_mode=info.st_mode & ~0o022)

            with patch.object(Path, "stat", deployment_stat):
                context, baseline = dispatcher.development_inputs(approval, policy)
            self.assertEqual(baseline, {"risk.py": b"limit = 5\n"})
            self.assertEqual(context["source_files"], {"risk.py": "limit = 5\n"})
            self.assertEqual(context["description"], approval.task)
            self.assertEqual(context["stop_generation"], 7)

    def test_dispatch_uses_one_context_through_provider_snapshot_and_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            claims = Path(directory).resolve()
            approval = ProviderDispatch("slack-" + "a"*24, "swayzprovider20261128a",
                                        "b"*64, 2000, "Add a module docstring to risk.py: Risk checks.")
            proposal = "c"*64
            policy = {"development": {"repository": "/approved", "baseline_files": ["risk.py"],
                                      "editable_files": ["risk.py"], "base_sha": "c" * 40}, "approval_db": "approvals", "control_auth_key": "key",
                      "image_digest": "image", "owner": "owner", "channel": "channel", "armed_at": 0}
            context = {"description": approval.task}
            baseline = {"risk.py": b"limit = 5\n"}
            prepared = {"state": "awaiting_operator_approval", "metadata": "/tmp/metadata",
                        "job_id": approval.slack_job, "proposal_sha256": proposal}
            real_stat = Path.stat

            def deployment_stat(path, *args, **kwargs):
                info = real_stat(path, *args, **kwargs)
                return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(dispatcher, "CLAIMS", claims))
                stack.enter_context(patch.object(os, "geteuid", return_value=0))
                stack.enter_context(patch.object(Path, "stat", deployment_stat))
                stack.enter_context(patch.object(dispatcher, "read_policy", return_value=policy))
                stack.enter_context(patch.object(dispatcher, "protected_json", return_value={
                    "approved_image_digests": ["image"], "state": "passed",
                }))
                key_file = SimpleNamespace(read_bytes=lambda: b"k"*32)
                stack.enter_context(patch.object(dispatcher, "trusted_root_file", return_value=key_file))
                lookup = stack.enter_context(patch.object(dispatcher, "find_approval", side_effect=[None, approval]))
                select = stack.enter_context(patch.object(dispatcher, "development_inputs", return_value=(context, baseline)))
                provider = stack.enter_context(patch.object(dispatcher, "run_provider", return_value={
                    "state": "operator_review_required", "provider_calls": 2,
                    "job_id": approval.provider_job, "proposal_sha256": proposal,
                    "docker_executed": False, "github_writes": 0,
                }))
                prepare = stack.enter_context(patch.object(dispatcher, "prepare_snapshot", return_value=prepared))
                execute = stack.enter_context(patch.object(dispatcher, "execute_snapshot", return_value={
                    "state": "passed", "cleanup_verified": True,
                }))
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    dispatcher.main()
                self.assertIn('"cleanup_verified": true', output.getvalue())
                self.assertIn('"routing_recommendation": "local_skill"', output.getvalue())
                self.assertTrue(lookup.call_args.kwargs["development"])
                select.assert_called_once_with(approval, policy)
                provider.assert_called_once_with(approval, policy, context=context)
                prepare.assert_called_once_with(approval, proposal, policy, context=context, baseline=baseline)
                execute.assert_called_once_with(approval, prepared, policy, context=context)
