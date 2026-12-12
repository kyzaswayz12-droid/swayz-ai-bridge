import sqlite3
import tempfile
import unittest
from pathlib import Path
from sti.knowledge import KnowledgeBank

class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()/"sti-research"
        self.bank=KnowledgeBank(self.root)
        self.addCleanup(self.bank.close)
        self.sha=self.bank.put(b"fixture evidence")
    def record(self,kind,parents=(),created_at=100):
        return self.bank.register(kind=kind,source_commit="a"*40,created_at=created_at,
            parents=list(parents),artifacts=[self.sha],metadata={"fixture":True})
    def test_lineage(self):
        e=self.record("market_evidence")
        d=self.record("dataset",[e])
        x=self.record("experiment",[d])
        m=self.record("model",[x])
        v=self.record("evaluation",[m,d])
        f=self.record("research_finding",[v])
        self.assertFalse(self.bank.get(f)["execution_authorised"])
        self.assertEqual(len(self.bank.summary()["records"]),6)
    def test_dedup(self):
        self.assertEqual(self.bank.put(b"fixture evidence"),self.sha)
        self.assertEqual(self.record("market_evidence"),self.record("market_evidence"))
    def test_wrong_lineage(self):
        with self.assertRaises(ValueError):
            self.record("model",[self.record("market_evidence")])
    def test_future_parent(self):
        with self.assertRaises(ValueError):
            self.record("dataset",[self.record("market_evidence",created_at=101)])
    def test_append_only(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.bank.db.execute("DELETE FROM evidence")
        self.record("market_evidence")
        with self.assertRaises(sqlite3.IntegrityError):
            self.bank.db.execute("UPDATE records SET kind='model'")
    def test_reopen(self):
        key=self.record("market_evidence")
        second=KnowledgeBank(self.root)
        try:
            self.assertEqual(second.read(self.sha),b"fixture evidence")
            self.assertEqual(second.get(key)["kind"],"market_evidence")
        finally:
            second.close()
    def test_wrong_directory(self):
        with self.assertRaises(ValueError):
            KnowledgeBank(self.root.parent/"continuous-learning")
