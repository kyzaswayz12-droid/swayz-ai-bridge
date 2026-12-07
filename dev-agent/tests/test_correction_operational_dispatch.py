import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock
from agent.slack_provider_dispatch import ProviderDispatch
from deployment import swayz_dispatch_slack_provider as dispatch

class OperationalCorrectionTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.claims=Path(folder.name)
        self.child="slack-"+"a"*24
        self.provider="swayzprovider19700101c"+"a"*24
        self.approval=ProviderDispatch(self.child,self.provider,"b"*64,1200,"Test risk")
        self.context={"description":"Test risk","receipt_sha256":"b"*64,
            "source_files":{"risk.py":"pass"},"editable_files":["tests/test_risk.py"],
            "stop_generation":1,"correction":{"request_sha256":"c"*64,
            "failed_proposal_sha256":"d"*64,"failure_evidence_sha256":"e"*64,
            "failure_category":"test_assertion_failure","failed_files":{"tests/test_risk.py":"peak=2000"}}}
        self.baseline={"risk.py":b"pass"}
        self.policy={"stop_generation":1,"development":{"baseline_files":["risk.py"],
            "editable_files":["tests/test_risk.py"]}}
        self.events=[]
        def mark(name,result):
            def call(*args):
                self.events.append(name)
                return result
            return Mock(side_effect=call)
        self.issue=mark("grant",{"state":"grant_published","job_id":self.provider,"provider_calls":0})
        self.worker=mark("worker",{"job_id":self.provider,"state":"operator_review_required",
            "proposal_sha256":"f"*64,"provider_calls":2,"docker_executed":False,"github_writes":0})
        self.prepare=mark("snapshot",{"job_id":self.child,"proposal_sha256":"f"*64,
            "state":"awaiting_operator_approval","metadata":"fixture"})
        self.execute=mark("execute",{"state":"passed","cleanup_verified":True})
        for name,value in (("CLAIMS",self.claims),("read_policy",Mock(return_value=self.policy)),
                           ("require_engaged_stop",Mock()),("assert_slack_armed",Mock())):
            p=patch.object(dispatch,name,value)
            p.start()
            self.addCleanup(p.stop)
        p=patch.object(dispatch.time,"time",return_value=1000)
        p.start()
        self.addCleanup(p.stop)

    def run_correction(self,**overrides):
        args=dict(context=self.context,baseline=self.baseline,issue_grant=self.issue,
            run_signed_worker=self.worker,prepare_reviewed=self.prepare,execute_reviewed=self.execute)
        return dispatch.run_correction_handoff(self.approval,self.policy,**{**args,**overrides})

    def test_ordered_handoff_and_no_replay(self):
        result=self.run_correction()
        self.assertEqual(result["state"],"passed")
        self.assertEqual(self.events,["grant","worker","snapshot","execute"])
        with self.assertRaises(FileExistsError):
            self.run_correction()
        self.assertEqual(self.events,["grant","worker","snapshot","execute"])

    def test_invalid_grant_stops_before_worker(self):
        self.issue.side_effect=None
        self.issue.return_value={"state":"blocked"}
        with self.assertRaises(PermissionError):
            self.run_correction()
        self.worker.assert_not_called()
        self.execute.assert_not_called()

    def test_review_rejection_stops_before_snapshot(self):
        self.worker.side_effect=None
        self.worker.return_value={"job_id":self.provider,"state":"review_rejected",
            "proposal_sha256":"f"*64,"provider_calls":2,"docker_executed":False,"github_writes":0}
        self.assertEqual(self.run_correction()["state"],"review_rejected")
        self.prepare.assert_not_called()
        self.execute.assert_not_called()

    def test_wrong_scope_rejected_before_grant(self):
        with self.assertRaises(PermissionError):
            self.run_correction(baseline={"risk.py":b"changed"})
        self.issue.assert_not_called()

    def test_disarmed_before_provider(self):
        dispatch.assert_slack_armed.side_effect=PermissionError("disarmed")
        with self.assertRaises(PermissionError):
            self.run_correction()
        self.issue.assert_not_called()


    def test_expired_approval_never_claims(self):
        with patch.object(dispatch.time,"time",return_value=1201):
            with self.assertRaises(PermissionError):
                self.run_correction()
        self.issue.assert_not_called()
        self.assertEqual(list(self.claims.iterdir()),[])

    def test_interrupted_worker_does_not_retry(self):
        self.worker.side_effect=TimeoutError("uncertain delivery")
        with self.assertRaises(TimeoutError):
            self.run_correction()
        with self.assertRaises(FileExistsError):
            self.run_correction()
        self.issue.assert_called_once()
        self.worker.assert_called_once()
        self.prepare.assert_not_called()

    def test_activation_absent_is_noop(self):
        from deployment import swayz_prepare_correction as admission
        with patch.object(admission,"ACTIVATION",self.claims/"absent.json"), \
             patch.object(admission,"_prepare_approved") as prepare:
            self.assertIsNone(dispatch.execute_activated_correction(self.policy))
            prepare.assert_not_called()

    def test_activation_mismatches_fail_before_admission(self):
        from deployment import swayz_prepare_correction as admission
        from datetime import datetime,timezone
        gate={"child_job":self.child,"request_sha256":"c"*64,
              "stop_generation":1,"expires_at":1100,"mode":"supervised_once"}
        activation=self.claims/"activation.json"
        activation.touch()
        with patch.object(admission,"ACTIVATION",activation), \
             patch.object(admission.os,"geteuid",return_value=0), \
             patch("agent.protected_admission_writer.require_engaged_stop"), \
             patch("agent.slack_offline_permit.assert_slack_armed"):
            now=datetime.fromtimestamp(1000,timezone.utc)
            for change in ({"expires_at":999},{"stop_generation":2},
                           {"request_sha256":"d"*64},{"child_job":"slack-"+"b"*24},
                           {"mode":"preflight_only"}):
                with self.subTest(change=change),patch.object(admission,"read_document",return_value={**gate,**change}):
                    with self.assertRaises(PermissionError):
                        admission.require_activation(self.child,"c"*64,self.policy,now)
            with patch.object(admission,"read_document",return_value=gate):
                self.assertEqual(admission.require_activation(self.child,"c"*64,self.policy,now),gate)
