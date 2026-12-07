import unittest
from unittest.mock import patch
from agent.release_launch_plan import launch_plan,execute_plan

class LaunchPlanTests(unittest.TestCase):
    @patch("agent.release_launch_plan.preflight")
    def test_worker_mapping(self,preflight):
        preflight.return_value={"execution_authorised":False}
        result=launch_plan("/fixture/"+"a"*40,host="droplet-2",
            target="development-agent",commit="a"*40,inventory={})
        self.assertEqual(result["module"],"agent.worker_control_server")
        self.assertTrue(result["requires_tls"])
        self.assertEqual(preflight.call_args.kwargs["entrypoint"],"agent/worker_control_server.py")
        self.assertFalse(result["execution_authorised"])

    @patch("agent.release_launch_plan.preflight")
    def test_bridge_mapping(self,preflight):
        preflight.return_value={}
        result=launch_plan("/fixture/"+"a"*40,host="droplet-1",
            target="slack-bridge",commit="a"*40,inventory={})
        self.assertEqual(result["module"],"app.main")
        self.assertFalse(result["execution_authorised"])

    def test_execution_disabled(self):
        with self.assertRaises(PermissionError):
            execute_plan({"execution_authorised":True})

    def test_trading_target_rejected(self):
        with self.assertRaises(PermissionError):
            launch_plan("/fixture",host="droplet-2",target="trading",
                commit="a"*40,inventory={})
