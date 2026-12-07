import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from agent.release_database_health import inspect_ledger
from agent.release_health import worker_health,runtime_health_probe

class DatabaseHealthTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"stop.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE agent_control(id INTEGER, stopped INTEGER)")
            db.execute("CREATE TABLE stop_generation(id INTEGER, generation INTEGER)")
            db.execute("INSERT INTO agent_control VALUES(1,1)")
            db.execute("INSERT INTO stop_generation VALUES(1,7)")
        self.path.chmod(0o600)

    @unittest.skipIf(os.geteuid()==0,"Fixture requires nonroot UID")
    def test_read_only_stop(self):
        before=self.path.read_bytes()
        self.assertEqual(inspect_ledger(self.path,"stop",service_uid=os.geteuid()),
                         {"role":"stop","readable":True,"stopped":True,"generation":7})
        self.assertEqual(before,self.path.read_bytes())

    @unittest.skipIf(os.geteuid()==0,"Fixture requires nonroot UID")
    def test_missing_schema(self):
        with self.assertRaises(PermissionError):
            inspect_ledger(self.path,"journal",service_uid=os.geteuid())

    def test_root_uid_rejected(self):
        with self.assertRaises(PermissionError):
            inspect_ledger(self.path,"stop",service_uid=0)

class WorkerHealthTests(unittest.TestCase):
    @patch("agent.release_stage_service.read_fixed",return_value=b"CA")
    @patch("ssl.SSLContext")
    @patch("agent.release_health.http.client.HTTPSConnection")
    def test_tls_rejection(self,conn,context,read):
        import ssl
        context.return_value.check_hostname=True
        context.return_value.verify_mode=ssl.CERT_REQUIRED
        response=conn.return_value.getresponse.return_value
        response.status=403
        response.read.return_value=b'{"detail":"Control request rejected"}'
        self.assertTrue(worker_health("/etc/swayz-arm/worker-health-ca.pem"))
        self.assertEqual(conn.call_args.args,("10.106.0.3",8443))
        response.status=200
        self.assertFalse(worker_health("/etc/swayz-arm/worker-health-ca.pem"))

    @patch("agent.release_stage_service.read_fixed",side_effect=PermissionError)
    def test_missing_ca(self,read):
        self.assertFalse(worker_health("/etc/swayz-arm/worker-health-ca.pem"))

    def test_wrong_target(self):
        self.assertFalse(runtime_health_probe("trading",42,"a"*40))
