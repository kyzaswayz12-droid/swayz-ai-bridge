import sqlite3
import unittest

from agent.development_failure_evidence import diagnose, read_evidence


JOB = "slack-" + "a"*24
ASSERTION = "FAIL: test_threshold\nAssertionError: private detail\nRan 2 tests in 0.01s\nFAILED (failures=1)\n"


class DevelopmentFailureEvidenceTests(unittest.TestCase):
    def test_classification_is_conservative(self):
        self.assertEqual(diagnose("failed",1,ASSERTION),"possible_assertion_failure")
        self.assertEqual(diagnose("blocked",1,ASSERTION),"blocked_manual_review")
        self.assertEqual(diagnose("failed",125,ASSERTION),"unknown_failure")
        self.assertEqual(diagnose("failed",1,"AssertionError: only"),"unknown_failure")
        self.assertEqual(diagnose("failed",1,ASSERTION+"x"*12000),"missing_or_truncated_output")
        self.assertEqual(diagnose("failed",1,"ERROR: import\nModuleNotFoundError: private\nRan 1 test in 0.01s\nFAILED (errors=1)"),"possible_dependency_failure")
        self.assertEqual(diagnose("passed",1,ASSERTION),"inconsistent")

    def test_read_only_summary_does_not_authorise_or_disclose_output(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE worker_jobs(job_id,state,exit_code,result_excerpt,updated_utc)")
        db.execute("INSERT INTO worker_jobs VALUES(?,?,?,?,?)",(JOB,"failed",1,ASSERTION,"2026-12-06T22:00:00Z"))
        before=list(db.iterdump())
        db.execute("PRAGMA query_only=ON")
        result=read_evidence(db,JOB)
        self.assertEqual(result["category"],"possible_assertion_failure")
        self.assertFalse(result["correction_authorised"])
        self.assertFalse(result["cleanup_independently_verified"])
        self.assertNotIn("private detail",str(result))
        self.assertEqual(len(result["evidence_sha256"]),64)
        self.assertEqual(result,read_evidence(db,JOB))
        self.assertEqual(list(db.iterdump()),before)
        self.assertEqual(read_evidence(db,"slack-"+"b"*24)["category"],"not_found")
        with self.assertRaises(ValueError):
            read_evidence(db,"../bad")
