import unittest
import hashlib
from agent.executor_terminal_evidence import sign_terminal
from agent.authenticated_failure_record import collect_failure


class AuthenticatedFailureTests(unittest.TestCase):
    def test_signed_cleanup_does_not_prove_cause_or_budget(self):
        key=b"k"*32
        identity={"job_id":"slack-"+"a"*24,"manifest_sha256":"b"*64,
                  "commit_sha":"c"*40,"image_digest":"sha256:"+"d"*64,
                  "request_sha256":"e"*64}
        envelope=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
                                "docker_executed":True},key)
        excerpt="FAIL: threshold\nAssertionError: secret\nRan 2 tests in 0.01s\nFAILED (failures=1)"
        result=collect_failure(envelope,key,identity=identity,journal_record=("failed",1,excerpt))
        self.assertTrue(result["cleanup_verified"])
        self.assertEqual(result["diagnostic_category"],"possible_assertion_failure")
        self.assertFalse(result["diagnostic_output_authenticated"])
        self.assertFalse(result["failure_cause_verified"])
        self.assertFalse(result["budget_reconciled"])
        self.assertFalse(result["correction_authorised"])
        self.assertNotIn("secret",str(result))
        for record in (("passed",0,excerpt),("failed",0,excerpt),("failed",True,excerpt)):
            with self.assertRaises(PermissionError):
                collect_failure(envelope,key,identity=identity,journal_record=record)
        with self.assertRaises(PermissionError):
            collect_failure(envelope,b"x"*32,identity=identity,journal_record=("failed",1,excerpt))

    def test_signed_exit_and_excerpt_reject_tampering(self):
        key=b"k"*32
        identity={"job_id":"slack-"+"a"*24,"manifest_sha256":"b"*64,
                  "commit_sha":"c"*40,"image_digest":"sha256:"+"d"*64,
                  "request_sha256":"e"*64}
        excerpt="ERROR: fixture\nValueError: Drawdown circuit breaker\nRan 2 tests in 0.01s\nFAILED (errors=1)"
        envelope=sign_terminal({**identity,"state":"failed","cleanup_verified":True,
                   "docker_executed":True,"exit_code":1,
                   "output_sha256":hashlib.sha256(excerpt.encode()).hexdigest()},key)
        result=collect_failure(envelope,key,identity=identity,journal_record=("failed",1,excerpt))
        self.assertTrue(result["diagnostic_output_authenticated"])
        self.assertEqual(result["diagnostic_category"],"possible_test_exception")
        self.assertFalse(result["failure_cause_verified"])
        for record in (("failed",2,excerpt),("failed",1,excerpt+" changed")):
            with self.assertRaises(PermissionError):
                collect_failure(envelope,key,identity=identity,journal_record=record)
