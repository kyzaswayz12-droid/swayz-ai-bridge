import tempfile
import unittest
from pathlib import Path
from sti.knowledge import KnowledgeBank,canonical
from sti.dataset import build_dataset
from sti.import_learner import AFTER_HOLDOUT

class DatasetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bank=KnowledgeBank(Path(tmp.name).resolve()/"sti-research")
        self.addCleanup(self.bank.close)
        self.t=AFTER_HOLDOUT
        self.scope=[1,"BTC",["x"]]
    def row(self,seq,start,end=None,learn=None,status="complete"):
        end=start+2 if end is None else end
        learn=end+1 if learn is None else learn
        return {"seq":seq,"event":str(seq),"scope":self.scope,"issued":self.t+start,
            "entry":self.t+start+1,"due":self.t+end,"learned_at":self.t+learn,
            "features":{"x":seq},"plan":{},"status":status,
            "training_label_available":status=="complete","policy":-3,"control":1}
    def batch(self,rows,snapshot="b"*64):
        sha=self.bank.put(canonical({"version":1,"source":"learner_paper_ledger","rows":rows}))
        return self.bank.register(kind="market_evidence",source_commit="a"*40,
            created_at=self.t+100,parents=[],artifacts=[sha],metadata={
            "source":"learner_paper_ledger","snapshot_sha256":snapshot,"cutoff":self.t+100,
            "rows":len(rows),"frozen_experiment":True,"training_approved":False})
    def build(self,records):
        return build_dataset(self.bank,records,scope=self.scope,train_end=self.t+30,
            validation_end=self.t+60,test_end=self.t+90,embargo_seconds=5,
            source_commit="c"*40,created_at=self.t+101)
    def test_splits_targets_and_quarantine(self):
        r=self.build([self.batch([self.row(1,1),self.row(2,35),self.row(3,65)])])
        self.assertEqual(r["counts"],{"train":1,"validation":1,"test":1})
        self.assertFalse(r["training_approved"])
        self.assertFalse(r["sealed_test"])
        import json
        d=json.loads(self.bank.read(self.bank.get(r["record"])["artifacts"][0]))
        self.assertEqual(d["partitions"]["train"][0]["y"]["net_advantage_bps"],-4)
    def test_boundary_late_and_embargo(self):
        r=self.build([self.batch([self.row(1,28),self.row(2,31),self.row(3,10,learn=31),self.row(4,65)])])
        self.assertEqual(r["excluded"]["purged_boundary_or_late"],3)
        self.assertEqual(r["counts"]["test"],1)
    def test_overlapping(self):
        r=self.build([self.batch([self.row(1,1,end=9),self.row(2,4),self.row(3,9)])])
        self.assertEqual(r["excluded"]["overlapping"],1)
        self.assertEqual(r["counts"]["train"],2)
    def test_incomplete(self):
        r=self.build([self.batch([self.row(1,1,status="incomplete")])])
        self.assertEqual(r["excluded"]["incomplete"],1)
    def test_duplicate_batches(self):
        a=self.row(1,1)
        r=self.build([self.batch([a]),self.batch([a,self.row(2,35)])])
        self.assertEqual(r["excluded"]["duplicates"],1)
        self.assertEqual(r["counts"]["train"],1)
    def test_conflicting_sequence(self):
        a=self.row(1,1)
        b=dict(a,policy=99)
        with self.assertRaises(ValueError):
            self.build([self.batch([a]),self.batch([b])])
    def test_mixed_snapshots(self):
        with self.assertRaises(ValueError):
            self.build([self.batch([self.row(1,1)]),self.batch([self.row(2,35)],snapshot="d"*64)])
    def test_future_features(self):
        a=self.row(1,1)
        a["plan"]={"known_at":self.t+2}
        with self.assertRaises(ValueError):
            self.build([self.batch([a])])
