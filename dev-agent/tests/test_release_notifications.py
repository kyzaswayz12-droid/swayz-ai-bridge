import unittest
from agent.release_authority import digest
from agent.release_notifications import review_message,decision_message

class NotificationTests(unittest.TestCase):
    def setUp(self):
        doc={"host":"droplet-2","target":"development-agent","commit":"a"*40,
             "previous_commit":"b"*40,"release_sha256":"c"*64,"artifact_sha256":"d"*64,
             "ci_run_id":99,"expires_at":1100,"execution_authorised":False}
        self.request={**doc,"request_sha256":digest(doc),"state":"awaiting_owner_decision"}

    def test_review_binds_full_digest(self):
        message=review_message(self.request)
        self.assertIn("swayz release approve "+self.request["request_sha256"],message)
        self.assertIn("swayz release reject "+self.request["request_sha256"],message)
        self.assertIn("NOT installed",message)

    def test_modified_review_rejected(self):
        self.request["commit"]="e"*40
        with self.assertRaises(PermissionError):
            review_message(self.request)

    def test_approval_not_installation(self):
        result={"request_sha256":"a"*64,"state":"approved_pending_independent_signature","execution_authorised":False}
        self.assertIn("Nothing installed",decision_message(result))
        result["execution_authorised"]=True
        with self.assertRaises(PermissionError):
            decision_message(result)
