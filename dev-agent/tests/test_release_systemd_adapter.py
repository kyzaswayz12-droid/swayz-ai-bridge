import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from agent.release_systemd_adapter import SystemdLifecycleAdapter

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tx=Mock()
        self.tx.generations=Path("/fixture/generations")
        self.tx.read.return_value={"commit":"a"*40,"files":{"agent/example.py":"b"*64}}
        self.command=Mock(return_value=True)
        self.adapter=SystemdLifecycleAdapter(self.tx,host="droplet-2",
            target="development-agent",service_uid=1001,expected_executable="/usr/bin/python3",
            health_probe=Mock(return_value=True),command=self.command)

    def test_wrong_target(self):
        with self.assertRaises(PermissionError):
            self.adapter.stop("trading")
        self.command.assert_not_called()

    def test_live_disabled(self):
        self.adapter.command=None
        with self.assertRaises(PermissionError):
            self.adapter._command("start")

    @patch("agent.release_systemd_adapter.Path.read_text",return_value="boot")
    @patch("agent.release_systemd_adapter.read_properties")
    def test_fixed_stop_start(self,props,boot):
        props.side_effect=[{"InvocationID":"c"*32},{"ActiveState":"inactive","MainPID":"0"}]
        self.assertTrue(self.adapter.stop("development-agent"))
        self.assertTrue(self.adapter.start("development-agent",self.tx.generations/("a"*40)))
        self.assertEqual([c.args[0] for c in self.command.call_args_list],[
            ("/usr/bin/systemctl","stop","--","swayz-arm-development.service"),
            ("/usr/bin/systemctl","start","--","swayz-arm-development.service")])

    def test_start_without_stop(self):
        with self.assertRaises(PermissionError):
            self.adapter.start("development-agent",self.tx.generations/("a"*40))
        self.command.assert_not_called()

    def test_arbitrary_operation(self):
        with self.assertRaises(PermissionError):
            self.adapter._command("enable")
        self.command.assert_not_called()
