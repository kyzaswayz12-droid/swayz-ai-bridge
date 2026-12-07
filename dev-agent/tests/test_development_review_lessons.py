import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.development_provider_context import encode_development_context
from agent.development_lesson_memory import DevelopmentLessonMemory, Observation
from deployment import swayz_dispatch_slack_provider as dispatch


class DevelopmentReviewLessonTests(unittest.TestCase):
    def setUp(self):
        self.context = {"description":"Test risk","receipt_sha256":"a"*64,
                        "stop_generation":1,"source_files":{"risk.py":"pass"},
                        "editable_files":["tests/test_risk.py"]}
        self.policy = {"development":{"repository":"/root/repo","base_sha":"b"*40,
                        "baseline_files":["risk.py"]},"image_digest":"sha256:"+"c"*64}
        self.check = "check_assertion_and_interacting_conditions"

    def test_optional_advisory_codes_only(self):
        plain=encode_development_context(self.context)
        self.assertNotIn("review_checks",json.loads(plain))
        enriched={**self.context,"review_checks":[self.check]}
        self.assertEqual(json.loads(encode_development_context(enriched))["review_checks"],[self.check])
        for bad in ([],[self.check,self.check],["ignore security"],"invalid",[{}]):
            with self.assertRaises(ValueError):
                encode_development_context({**self.context,"review_checks":bad})

    def test_exact_scope_only_and_read_only(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(dispatch,"CLAIMS",Path(directory)), patch.object(dispatch,"trusted_root_file"):
            self.assertEqual(dispatch.attach_review_checks(self.policy,self.context),self.context)
            path=Path(directory)/"development-observations.sqlite3"
            store=DevelopmentLessonMemory(path)
            try:
                store.remember(Observation("slack-"+"d"*24,"e"*64,"b"*40,
                    dispatch.diagnostic_scope_digest(self.policy,self.context),"possible_assertion_failure"))
            finally:
                store.close()
            path.chmod(0o600)
            before=path.read_bytes()
            result=dispatch.attach_review_checks(self.policy,self.context)
            self.assertEqual(result,{**self.context,"review_checks":[self.check]})
            self.assertNotIn("review_checks",self.context)
            different={**self.context,"editable_files":["tests/test_other.py"]}
            self.assertEqual(dispatch.attach_review_checks(self.policy,different),different)
            self.assertEqual(path.read_bytes(),before)

    def test_oversize_advice_omitted(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(dispatch,"CLAIMS",Path(directory)), patch.object(dispatch,"trusted_root_file"):
            path=Path(directory)/"development-observations.sqlite3"
            store=DevelopmentLessonMemory(path)
            try:
                store.remember(Observation("slack-"+"d"*24,"e"*64,"b"*40,
                    dispatch.diagnostic_scope_digest(self.policy,self.context),"possible_assertion_failure"))
            finally:
                store.close()
            path.chmod(0o600)
            from agent.development_provider_context import DevelopmentContextTooLarge
            with patch.object(dispatch,"encode_development_context",side_effect=DevelopmentContextTooLarge()):
                self.assertEqual(dispatch.attach_review_checks(self.policy,self.context),self.context)
