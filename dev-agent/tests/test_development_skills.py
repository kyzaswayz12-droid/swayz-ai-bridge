import subprocess
import tempfile
import unittest
from pathlib import Path

from agent.development_skills import MODULE_DOCSTRING, route_development


class DevelopmentSkillTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "example.py"

    def run_local(self, path="example.py"):
        return route_development("Document the module", repository=self.root,
                                 skill_name=MODULE_DOCSTRING.name, path=path,
                                 description="Example module.")

    def test_local_skill_returns_an_applicable_patch_without_changing_source(self):
        original = b"#!/usr/bin/env python3\n# coding: utf-8\nfrom __future__ import annotations\nanswer = 42"
        self.source.write_bytes(original)
        result = self.run_local()
        self.assertEqual(result["state"], "patch_ready")
        self.assertEqual(result["checks"], ["syntax", "unchanged_ast_except_docstring"])
        self.assertEqual(self.source.read_bytes(), original)
        subprocess.run(["git", "apply", "--check", "-"], cwd=self.root,
                       input=result["patch"], text=True, check=True, capture_output=True)

    def test_existing_docstring_is_an_idempotent_success(self):
        self.source.write_text('"""Existing documentation."""\n', encoding="utf-8")
        self.assertEqual(self.run_local()["state"], "already_present")

    def test_unfamiliar_request_is_prepared_for_help(self):
        result = route_development("Add a recovery policy", repository=self.root)
        self.assertEqual(result["state"], "advice_needed")
        self.assertEqual(result["request"]["task"], "Add a recovery policy")
        self.assertNotIn("repository", result["request"])

    def test_unsafe_or_invalid_local_input_does_not_escalate(self):
        self.source.write_text("incomplete =\n", encoding="utf-8")
        self.assertEqual(self.run_local()["state"], "local_rejected")
        self.assertEqual(self.run_local("../external.py")["state"], "local_rejected")
        (self.root / "linked.py").symlink_to(self.source)
        self.assertEqual(self.run_local("linked.py")["state"], "local_rejected")


if __name__ == "__main__":
    unittest.main()
