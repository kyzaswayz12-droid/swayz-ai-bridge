import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import json

from agent.slack_provider_dispatch import ProviderDispatch, dispatch_once
from agent.verified_development import development_statistics, find_verified_solution, solution_scope


class VerifiedDevelopmentTests(unittest.TestCase):
    base = "a" * 40
    patch = "--- a/example.py\n+++ b/example.py\n"
    scope = "scope"
    job = "slack-" + "a" * 24
    task = "Document the example."

    def outcomes(self, execution):
        approval = ProviderDispatch(self.job, "provider-job", "receipt", 900, self.task)
        proposal = "b" * 64
        provider = Mock(return_value={
            "job_id": approval.provider_job, "state": "operator_review_required", "provider_calls": 2,
            "proposal_sha256": proposal, "docker_executed": False, "github_writes": 0,
        })
        prepared = Mock(return_value={
            "job_id": self.job, "state": "awaiting_operator_approval", "proposal_sha256": proposal,
            "metadata": "/metadata", "patch_sha256": hashlib.sha256(self.patch.encode()).hexdigest(),
        })
        with tempfile.TemporaryDirectory() as directory:
            def dispatch():
                return dispatch_once(approval, claims=directory, run_provider=provider, prepare_reviewed=prepared,
                                     execute_reviewed=lambda *_: execution, solution_scope=self.scope)
            if execution["cleanup_verified"]:
                dispatch()
            else:
                with self.assertRaises(PermissionError):
                    dispatch()
            with self.assertRaises(FileExistsError):
                dispatch()
            provider.assert_called_once_with(approval)
            result = json.loads((Path(directory) / f"{self.job}.result.json").read_text())
        return [result]

    def lookup(self, outcomes, **overrides):
        options = {"scope": self.scope, "task": self.task, "base_sha": self.base,
                   "read_patch": lambda _: {"base_sha": self.base, "patch": self.patch}}
        return find_verified_solution(outcomes, **{**options, **overrides})

    def test_verified_outcome_is_reusable_without_another_provider_call(self):
        rows = self.outcomes({"state": "passed", "cleanup_verified": True})
        result = self.lookup(rows)
        self.assertEqual((result["state"], result["patch"], result["provider_calls"]),
                         ("verified_reference", self.patch, 0))
        self.assertEqual(development_statistics(rows, self.scope), {
            "by_state": {"passed": 1}, "verified_references": 1,
            "confirmed_provider_calls": 2, "outcomes_with_unknown_provider_calls": 0,
        })
        self.assertEqual(self.lookup(rows, task="Different task")["state"], "no_verified_reference")
        self.assertEqual(self.lookup(rows, scope="different")["state"], "no_verified_reference")
        self.assertEqual(self.lookup(rows, base_sha="b" * 40)["state"], "no_verified_reference")
        changed = lambda _: {"base_sha": self.base, "patch": "changed"}
        self.assertEqual(self.lookup(rows, read_patch=changed)["state"], "no_verified_reference")

    def test_cleanup_failure_cannot_be_reused(self):
        rows = self.outcomes({"state": "passed", "cleanup_verified": False})
        patch_reader = Mock()
        self.assertEqual(self.lookup(rows, read_patch=patch_reader)["state"], "no_verified_reference")
        patch_reader.assert_not_called()
        self.assertEqual(development_statistics(rows, self.scope)["confirmed_provider_calls"], 2)

    def test_scope_changes_with_test_image_or_writable_files(self):
        first = {"development": {"repository": "/approved", "base_sha": self.base,
                                 "editable_files": ["a.py", "b.py"]}, "image_digest": "image1"}
        second = {"development": {**first["development"], "editable_files": ["b.py", "a.py"]},
                  "image_digest": "image1"}
        self.assertEqual(solution_scope(first), solution_scope(second))
        second["image_digest"] = "image2"
        self.assertNotEqual(solution_scope(first), solution_scope(second))
