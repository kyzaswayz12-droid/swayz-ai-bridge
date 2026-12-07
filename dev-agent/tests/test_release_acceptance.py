import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from agent.release_acceptance import CombinedHealth,build_rehearsal_lifecycle

class CombinedTests(unittest.TestCase):
    def setUp(self):
        self.tx=Mock()
        self.tx.root=Path("/fixture/arm-fixture-test")
        self.tx.generations=self.tx.root/"generations"
        self.tx.read.return_value={"commit":"a"*40,"files":{"agent/worker_control_server.py":"b"*64}}
        self.listener=Mock(return_value=True)
        self.health=CombinedHealth(self.tx,host="droplet-2",target="development-agent",
            service_uid=1001,ledger_paths={"replay":"/r","stop":"/s","journal":"/j"},
            listener_owner=self.listener)
        for name,value in (("launch_plan",{}),("runtime_health_probe",True),
                           ("worker_ledgers",{r:{"readable":True} for r in ("replay","stop","journal")})):
            p=patch("agent.release_acceptance."+name,return_value=value)
            setattr(self,name,p.start())
            self.addCleanup(p.stop)

    def probe(self):
        return self.health("development-agent",42,"a"*40)

    def test_combined_success(self):
        self.assertTrue(self.probe())
        self.assertEqual(self.listener.call_count,2)
        self.worker_ledgers.assert_called_once()

    def test_tls_failure(self):
        self.runtime_health_probe.return_value=False
        self.assertFalse(self.probe())
        self.worker_ledgers.assert_not_called()

    def test_database_failure(self):
        self.worker_ledgers.side_effect=PermissionError()
        self.assertFalse(self.probe())

    def test_listener_substitution(self):
        self.listener.side_effect=[True,False]
        self.assertFalse(self.probe())

    def test_launcher_failure(self):
        self.launch_plan.side_effect=PermissionError()
        self.assertFalse(self.probe())

    def test_missing_ledger(self):
        self.worker_ledgers.return_value={"stop":{"readable":True}}
        self.assertFalse(self.probe())

    def test_production_factory_denied(self):
        self.tx.root=Path("/var/lib/swayz-arm-install/development-agent")
        with self.assertRaises(PermissionError):
            build_rehearsal_lifecycle(self.tx,host="droplet-2",target="development-agent",
                service_uid=1001,expected_executable="/usr/bin/python3",ledger_paths={},
                listener_owner=self.listener,approved_files=frozenset({"agent/worker_control_server.py"}))
