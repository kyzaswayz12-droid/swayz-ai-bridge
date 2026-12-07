import unittest
from dataclasses import replace
from agent.release_runtime import RuntimeEvidence,verify_runtime
from agent.release_observer import read_properties
from unittest.mock import patch,Mock

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.e=RuntimeEvidence("droplet-2","development-agent","a"*40,"b"*64,
            "c"*32,42,1001,200,"12345678-1234-1234-1234-123456789abc",
            True,True,"/fixture/generations/"+"a"*40)
        self.policy=dict(host=self.e.host,target=self.e.target,commit=self.e.commit,
            manifest_sha256=self.e.manifest_sha256,generation_path=self.e.generation_path,
            service_uid=1001,boot_id=self.e.boot_id,previous_invocation="d"*32,minimum_start_ticks=100)

    def test_exact_runtime(self):
        self.assertEqual(verify_runtime(self.e,**self.policy),self.e.commit)

    def test_mismatches(self):
        for key,value in dict(host="droplet-1",target="slack-bridge",commit="f"*40,
            manifest_sha256="f"*64,invocation_id="d"*32,main_pid=1,uid=0,
            process_start_ticks=99,boot_id="wrong",active=False,healthy=False,
            generation_path="/wrong").items():
            with self.subTest(key=key),self.assertRaises(PermissionError):
                verify_runtime(replace(self.e,**{key:value}),**self.policy)

    @patch("agent.release_observer.subprocess.run")
    def test_arbitrary_unit_rejected(self,run):
        with self.assertRaises(PermissionError):
            read_properties("trading")
        run.assert_not_called()

    @patch("agent.release_observer.subprocess.run")
    def test_fixed_read_only_command(self,run):
        run.return_value=Mock(stdout="Id=swayz-arm-development.service\nActiveState=active\nSubState=running\nMainPID=42\nInvocationID="+"c"*32+"\nControlGroup=/system.slice/swayz-arm-development.service\n")
        self.assertEqual(read_properties("development-agent")["MainPID"],"42")
        args=run.call_args.args[0]
        self.assertEqual(args[:2],["/usr/bin/systemctl","show"])
        self.assertEqual(args[-1],"swayz-arm-development.service")

    @patch("agent.release_observer.subprocess.run")
    def test_ambiguous_evidence_rejected(self,run):
        run.return_value=Mock(stdout="Id=swayz-arm-development.service\nId=other.service\n")
        with self.assertRaises(PermissionError):
            read_properties("development-agent")
