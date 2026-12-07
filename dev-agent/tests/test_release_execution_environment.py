import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from agent.release_execution_environment import execution_environment
from agent.release_acceptance import build_host_observer

class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tx=Mock()
        self.tx.generations=Path("/fixture/generations")
        self.tx.read.return_value={"commit":"a"*40,"files":{"agent/worker_control_server.py":"b"*64}}
        for name,value in (("os.geteuid",0),("os.getgrouplist",[1001]),
                           ("launch_plan",{"module":"agent.worker_control_server"})):
            p=patch("agent.release_execution_environment."+name,return_value=value)
            setattr(self,name.replace(".","_"),p.start())
            self.addCleanup(p.stop)
        p=patch("pwd.getpwnam",return_value=Mock(pw_uid=1001,pw_gid=1001,pw_name="swayzarmworker"))
        self.account=p.start()
        self.addCleanup(p.stop)
        p=patch("agent.release_execution_environment.protected_path",side_effect=lambda p,**kw:p)
        self.paths=p.start()
        self.addCleanup(p.stop)

    def environment(self):
        return execution_environment(self.tx,host="droplet-2",target="development-agent")

    def test_fixed_invocation_not_authorised(self):
        result=self.environment()
        self.assertEqual(result["argv"],["/opt/swayz-arm/runtime/development-agent/bin/python","-I","-B",
                                         "/opt/swayz-arm/runtime/development-agent/bootstrap.py"])
        self.assertFalse(result["execution_authorised"])

    def test_root_service_rejected(self):
        self.account.return_value.pw_uid=0
        with self.assertRaises(PermissionError):
            self.environment()

    def test_supplementary_group_rejected(self):
        self.os_getgrouplist.return_value=[1001,999]
        with self.assertRaises(PermissionError):
            self.environment()

    def test_unprotected_runtime_rejected(self):
        self.paths.side_effect=PermissionError
        with self.assertRaises(PermissionError):
            self.environment()

    def test_nonroot_manager_rejected(self):
        self.os_geteuid.return_value=1001
        with self.assertRaises(PermissionError):
            self.environment()

    @patch("agent.release_runtime.verify_runtime",return_value="a"*40)
    @patch("agent.release_observer.observe")
    @patch("agent.release_acceptance.Path.read_text",return_value="boot")
    def test_host_observer_wires_concrete_listener(self,boot,observe,verify):
        from agent.release_listener import listener_owner
        result=build_host_observer(self.tx,host="droplet-2",target="development-agent",ledger_paths={})
        self.assertIs(observe.call_args.kwargs["health_probe"].listener_owner,listener_owner)
        self.assertFalse(result["execution_authorised"])
