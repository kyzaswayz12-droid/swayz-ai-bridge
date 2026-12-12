import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from sti import acquire_kraken as a
from sti.history import START,END
from sti.knowledge import KnowledgeBank,digest

class Response(io.BytesIO):
    status=200
    def __init__(self,raw,url):
        super().__init__(raw)
        self.url=url
        self.headers={"Content-Length":str(len(raw))}
    def geturl(self):
        return self.url

class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.path=self.root/"full.zip"
        self.bank=KnowledgeBank(self.root/"sti-research")
        self.addCleanup(self.bank.close)
    def archive(self,missing=False,duplicate=False):
        raw=f"{START},10,11,9,10,1,1\n{END},20,21,19,20,1,1\n"
        with zipfile.ZipFile(self.path,"w") as z:
            z.writestr("data/XBTUSD_60.csv",raw)
            if not missing:
                z.writestr("data/ETHUSD_60.csv",raw)
            if duplicate:
                z.writestr("other/XBTUSD_60.csv",raw)
        return digest(self.path.read_bytes())
    def test_extract_protected_period(self):
        self.archive()
        result=a.eligible_members(self.path)
        self.assertEqual(set(result),{"XBTUSD","ETHUSD"})
        for _,raw,stats in result.values():
            self.assertEqual(stats["bars"],1)
            self.assertNotIn(str(END).encode(),raw)
    def test_missing_member(self):
        self.archive(missing=True)
        with self.assertRaises(ValueError):
            a.eligible_members(self.path)
    def test_duplicate_member(self):
        self.archive(duplicate=True)
        with self.assertRaises(ValueError):
            a.eligible_members(self.path)
    def test_checksum_mismatch(self):
        self.archive()
        with self.assertRaises(ValueError):
            a.register_archive(self.bank,self.path,source_commit="a"*40,created_at=END,receipts=[])
        self.assertEqual(self.bank.summary()["records"],{})
    def test_register_verified_fixture(self):
        sha=self.archive()
        with patch.object(a,"PUBLISHED_SHA",sha):
            result=a.register_archive(self.bank,self.path,source_commit="a"*40,created_at=END,receipts=[])
        self.assertFalse(result["training_approved"])
        self.assertEqual(len(result["assets"]),2)
    def test_download_checksum_and_fixed_urls(self):
        payload=b"sample"
        with patch.object(a,"PUBLISHED_SHA",digest(payload*5)),patch.object(a,"build_opener") as opener:
            opener.return_value.open.side_effect=lambda request,timeout:Response(payload,request.full_url)
            receipts=a.download(self.path,budget=30)
        self.assertEqual(self.path.read_bytes(),payload*5)
        self.assertEqual([r["url"] for r in receipts],[a.BASE+p for p in a.PARTS])
    def test_download_budget(self):
        with patch.object(a,"build_opener") as opener:
            opener.return_value.open.side_effect=lambda request,timeout:Response(b"123",request.full_url)
            with self.assertRaises(ValueError):
                a.download(self.path,budget=2)
    def test_download_wrong_url(self):
        with patch.object(a,"build_opener") as opener:
            opener.return_value.open.return_value=Response(b"123","https://other.example")
            with self.assertRaises(ValueError):
                a.download(self.path,budget=30)
    def test_download_bad_digest(self):
        with patch.object(a,"build_opener") as opener:
            opener.return_value.open.side_effect=lambda request,timeout:Response(b"123",request.full_url)
            with self.assertRaises(ValueError):
                a.download(self.path,budget=30)
