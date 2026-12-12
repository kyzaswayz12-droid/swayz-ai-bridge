import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from sti.knowledge import KnowledgeBank
from sti.import_learner import import_batch, AFTER_HOLDOUT

class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.path=root/"learner-snapshot.sqlite3"
        self.bank=KnowledgeBank(root/"sti-research")
        self.addCleanup(self.bank.close)
        self.t=AFTER_HOLDOUT
        with sqlite3.connect(self.path) as db:
            db.executescript("""CREATE TABLE decisions(seq INTEGER PRIMARY KEY,scope TEXT,event TEXT,sid INTEGER,
            issued INTEGER,entry INTEGER,due INTEGER,features TEXT,plan TEXT,incumbent TEXT,candidate TEXT,prediction TEXT);
            CREATE TABLE outcomes(seq INTEGER PRIMARY KEY,learned_at INTEGER,status TEXT,detail TEXT,policy REAL,control REAL);""")
            for i in range(1,4):
                db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i,'[1,"BTC",["x"]]',str(i),1,self.t,self.t+1,self.t+2,'{"x":1}','{}',None,None,'{"choice":"comparator"}'))
            db.execute("INSERT INTO outcomes VALUES(1,?,'complete','{}',3,0)",(self.t+3,))
            db.execute("INSERT INTO outcomes VALUES(2,?,'incomplete','{}',NULL,NULL)",(self.t+4,))
        self.path.chmod(0o400)
    def run_import(self,**kwargs):
        return import_batch(self.bank,self.path,source_commit="a"*40,cutoff=self.t+10,**kwargs)
    def test_import_and_source_unchanged(self):
        before=hashlib.sha256(self.path.read_bytes()).hexdigest()
        r=self.run_import()
        self.assertEqual(r["imported"],2)
        self.assertFalse(r["training_approved"])
        doc=self.bank.get(r["record"])
        self.assertEqual(doc["metadata"]["complete"],1)
        self.assertTrue(doc["metadata"]["frozen_experiment"])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)
        self.assertEqual(self.run_import()["record"],r["record"])
    def test_pagination(self):
        r=self.run_import(limit=1)
        self.assertEqual(r["next_after_seq"],1)
        self.assertEqual(self.run_import(after_seq=1)["next_after_seq"],2)
        self.assertEqual(self.run_import(after_seq=2)["imported"],0)
    def test_writable_snapshot_rejected(self):
        self.path.chmod(0o600)
        with self.assertRaises(PermissionError):
            self.run_import()
    def test_sidecar_rejected(self):
        Path(str(self.path)+"-wal").touch()
        with self.assertRaises(PermissionError):
            self.run_import()
    def test_future_feature_rejected_atomically(self):
        self.path.chmod(0o600)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE decisions SET plan=? WHERE seq=2",('{"known_at":'+str(self.t+1)+'}',))
        self.path.chmod(0o400)
        with self.assertRaises(ValueError):
            self.run_import()
        self.assertEqual(self.bank.summary()["records"],{})
    def test_excludes_unsettled_and_later_outcomes(self):
        r=import_batch(self.bank,self.path,source_commit="a"*40,cutoff=self.t+3)
        self.assertEqual(r["imported"],1)
    def test_frozen_holdout_rejected(self):
        self.path.chmod(0o600)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE decisions SET issued=? WHERE seq=1",(self.t-1,))
        self.path.chmod(0o400)
        with self.assertRaises(ValueError):
            self.run_import()
