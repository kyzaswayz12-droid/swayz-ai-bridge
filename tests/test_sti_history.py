import tempfile
import unittest
from pathlib import Path
from sti.history import START,END,INTERVAL,inspect_csv,coverage,ingest
from sti.knowledge import KnowledgeBank,digest

def fixture(n=200,start=START):
    return "".join(f"{start+i*INTERVAL},{100+i},{101+i},{99+i},{100+i},10,3\n" for i in range(n)).encode()

class HistoryTests(unittest.TestCase):
    def test_coverage(self):
        report=coverage(inspect_csv(fixture()))
        self.assertEqual(report["classified_hours"],31)
        self.assertEqual(report["regime_hours"]["rising"],31)
        self.assertFalse(report["liquidity_shortage_verified"])
    def test_holdout_and_validation_rejected(self):
        with self.assertRaises(ValueError):
            inspect_csv(fixture(2,END-INTERVAL))
    def test_duplicate(self):
        with self.assertRaises(ValueError):
            inspect_csv(fixture(1)*2)
    def test_gap_resets_lookback(self):
        raw=fixture(180)+fixture(180,START+181*INTERVAL)
        report=coverage(inspect_csv(raw))
        self.assertEqual(report["gap_events"],1)
        self.assertEqual(report["missing_hours"],1)
        self.assertEqual(report["classified_hours"],22)
    def test_current_candle_not_used(self):
        raw=fixture(170)
        rows=inspect_csv(raw)
        report=coverage(rows)
        rows[-1]=(rows[-1][0],1,2,1,1,100000,3)
        self.assertEqual(report,coverage(rows))
    def test_invalid_prices(self):
        with self.assertRaises(ValueError):
            inspect_csv(f"{START},10,9,8,10,1,1\n".encode())
    def test_ingest_quarantine(self):
        with tempfile.TemporaryDirectory() as temp:
            bank=KnowledgeBank(Path(temp).resolve()/"sti-research")
            try:
                raw=fixture()
                with self.assertRaises(ValueError):
                    ingest(bank,raw,pair="XBTUSD",expected_sha256="a"*64,source_commit="b"*40,created_at=END)
                r=ingest(bank,raw,pair="XBTUSD",expected_sha256=digest(raw),source_commit="b"*40,created_at=END)
                self.assertFalse(r["training_approved"])
                self.assertFalse(bank.get(r["record"])["metadata"]["source_authenticity_verified"])
            finally:
                bank.close()
