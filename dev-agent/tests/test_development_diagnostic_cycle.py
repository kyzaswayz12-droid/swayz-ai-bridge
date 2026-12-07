import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent.development_diagnostic_cycle import observe_job


class DiagnosticCycleTests(unittest.TestCase):
    def test_journal_to_memory_and_guidance(self):
        with tempfile.TemporaryDirectory() as directory:
            journal=Path(directory)/"journal.sqlite"
            memory=Path(directory)/"memory.sqlite"
            job="slack-"+"a"*24
            blocked="slack-"+"b"*24
            output="FAIL: threshold\nAssertionError: confidential\nRan 2 tests in 0.01s\nFAILED (failures=1)\n"
            with sqlite3.connect(journal) as db:
                db.execute("CREATE TABLE worker_jobs(job_id,state,exit_code,result_excerpt,updated_utc)")
                db.executemany("INSERT INTO worker_jobs VALUES(?,?,?,?,?)",[
                    (job,"failed",1,output,"2026-12-06T22:00:00Z"),
                    (blocked,"blocked",1,output,"2026-12-06T22:00:00Z")])
            before=journal.read_bytes()
            scope=dict(base_sha="c"*40,scope_sha256="d"*64)
            result=observe_job(journal,memory,job_id=job,**scope)
            self.assertTrue(result["observation_added"])
            self.assertEqual(result["category"],"possible_assertion_failure")
            self.assertEqual(result["review_checks"][0]["observations"],1)
            self.assertIn("interacting_conditions",result["review_checks"][0]["check"])
            self.assertFalse(result["execution_authorised"])
            self.assertFalse(result["verified_fix"])
            self.assertEqual(result["provider_calls"],0)
            self.assertNotIn("confidential",str(result))
            self.assertFalse(observe_job(journal,memory,job_id=job,**scope)["observation_added"])
            self.assertFalse(observe_job(journal,memory,job_id=blocked,**scope)["observation_added"])
            self.assertFalse(observe_job(journal,memory,job_id="slack-"+"e"*24,**scope)["observation_added"])
            with self.assertRaises(PermissionError):
                observe_job(journal,journal,job_id=job,**scope)
            with self.assertRaises(PermissionError):
                observe_job(journal,memory,job_id=job,base_sha="f"*40,scope_sha256="d"*64)
            self.assertEqual(journal.read_bytes(),before)
