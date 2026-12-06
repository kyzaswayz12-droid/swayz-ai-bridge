from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from agent.development_lesson_memory import DevelopmentLessonMemory, Observation


class DevelopmentLessonMemoryTests(unittest.TestCase):
    def test_persistent_scope_and_duplicate_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"memory.sqlite"
            o = Observation("slack-"+"a"*24,"b"*64,"c"*40,"d"*64,"possible_assertion_failure")
            memory = DevelopmentLessonMemory(path)
            try:
                self.assertTrue(memory.remember(o))
                self.assertFalse(memory.remember(o))
                with self.assertRaises(PermissionError):
                    memory.remember(replace(o,category="possible_test_exception"))
                with self.assertRaises(PermissionError):
                    memory.remember(replace(o,job_id="slack-"+"e"*24))
                with self.assertRaises(ValueError):
                    memory.remember(replace(o,category="verified_fix"))
            finally:
                memory.close()
            memory = DevelopmentLessonMemory(path)
            try:
                self.assertEqual(memory.hints(base_sha=o.base_sha,scope_sha256=o.scope_sha256),
                    [{"category":"possible_assertion_failure","observations":1,
                      "review_check":"check_assertion_and_interacting_conditions",
                      "verified_fix":False,"execution_authorised":False}])
                self.assertEqual(memory.hints(base_sha="a"*40,scope_sha256=o.scope_sha256),[])
                self.assertEqual(memory.hints(base_sha=o.base_sha,scope_sha256="e"*64),[])
                with self.assertRaises(ValueError):
                    memory.hints(base_sha="bad",scope_sha256=o.scope_sha256)
            finally:
                memory.close()
