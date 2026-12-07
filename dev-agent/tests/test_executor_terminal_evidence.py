import unittest
from agent.executor_terminal_evidence import sign_terminal, verify_terminal


class ExecutorTerminalEvidenceTests(unittest.TestCase):
    def test_signed_failure_does_not_authorise_correction(self):
        key=b"k"*32
        identity={"job_id":"slack-"+"a"*24,"manifest_sha256":"b"*64,
                  "commit_sha":"c"*40,"image_digest":"sha256:"+"d"*64,
                  "request_sha256":"e"*64}
        document={**identity,"state":"failed","cleanup_verified":True,"docker_executed":True}
        envelope=sign_terminal(document,key)
        result=verify_terminal(envelope,key,**identity)
        self.assertTrue(result["host_signature_verified"])
        self.assertFalse(result["failure_cause_verified"])
        self.assertFalse(result["budget_reconciled"])
        self.assertFalse(result["correction_authorised"])
        for field,value in (("job_id","different"),("manifest_sha256","f"*64),
                            ("commit_sha","f"*40),("image_digest","sha256:"+"f"*64),
                            ("request_sha256","f"*64)):
            with self.assertRaises(PermissionError):
                verify_terminal(envelope,key,**{**identity,field:value})
        with self.assertRaises(PermissionError):
            verify_terminal(envelope,b"x"*32,**identity)
        with self.assertRaises(PermissionError):
            verify_terminal({**envelope,"document":{**document,"state":"passed"}},key,**identity)
        for change in ({"cleanup_verified":False},{"docker_executed":False},{"state":"running"},
                       {"output":"untrusted text"},{"cleanup_verified":1}):
            with self.assertRaises(ValueError):
                sign_terminal({**document,**change},key)
        blocked=sign_terminal({**document,"state":"blocked","cleanup_verified":False},key)
        self.assertFalse(verify_terminal(blocked,key,**identity)["correction_authorised"])
