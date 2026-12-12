import tempfile
import unittest
from pathlib import Path
from sti.knowledge import KnowledgeBank
from sti.benchmark import run_synthetic,FAMILIES,fixture,metrics

class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bank=KnowledgeBank(Path(tmp.name).resolve()/"sti-research")
        self.addCleanup(self.bank.close)
    def test_all_models_and_lineage(self):
        result=run_synthetic(self.bank,source_commit="a"*40,created_at=100)
        self.assertEqual(set(result["metrics"]),set(FAMILIES))
        self.assertTrue(result["synthetic_only"])
        self.assertFalse(result["promotion_eligible"])
        self.assertFalse(result["execution_authorised"])
        for name in FAMILIES:
            self.assertEqual(result["metrics"][name]["validation"]["rows"],110)
            self.assertEqual(result["metrics"][name]["test"]["rows"],120)
            record=self.bank.get(result["evaluations"][name])
            self.assertEqual(record["kind"],"evaluation")
            self.assertFalse(record["execution_authorised"])
        self.assertEqual(self.bank.summary()["records"]["model"],5)
        best=max(FAMILIES,key=lambda n:result["metrics"][n]["validation"]["mean_net_bps"])
        self.assertEqual(result["selected_on_validation"],best)
    def test_fixture_reproducible(self):
        import numpy as np
        for a,b in zip(fixture(),fixture()):
            self.assertTrue(np.array_equal(a,b))
    def test_cost_aware_comparator(self):
        import numpy as np
        result=metrics(np.array([1,-1]),np.array([-5,-3]),np.array([-8,0]))
        self.assertEqual(result["mean_net_bps"],-2.5)
        self.assertEqual(result["choice_accuracy"],1)
    def test_no_external_dataset_argument(self):
        with self.assertRaises(TypeError):
            run_synthetic(self.bank,source_commit="a"*40,created_at=100,dataset="frozen")
