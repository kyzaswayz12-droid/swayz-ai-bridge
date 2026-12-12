import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sti import acquire_kraken as a,history_approval as h,approval_handoff as handoff
from sti.history import START,END,INTERVAL
from sti.knowledge import KnowledgeBank,digest

class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        self.bank=KnowledgeBank(root/"sti-research")
        self.addCleanup(self.bank.close)
        self.path=root/"full.zip"
        raw="".join(f"{START+i*INTERVAL},{100+i},{101+i},{99+i},{100+i},10,3\n" for i in range(200))
        with zipfile.ZipFile(self.path,"w") as z:
            for name in a.MEMBERS:
                z.writestr(name,raw)
        data=self.path.read_bytes()
        for module in (a,h):
            p=patch.object(module,"PUBLISHED_SHA",digest(data))
            p.start()
            self.addCleanup(p.stop)
        chunks=[data[:1],data[1:2],data[2:3],data[3:4],data[4:]]
        self.receipts=[{"url":a.BASE+n,"bytes":len(c),"sha256":digest(c)} for n,c in zip(a.PARTS,chunks)]
        self.record=a.register_archive(self.bank,self.path,source_commit="a"*40,created_at=END,
            receipts=self.receipts)["assets"]["XBTUSD"]["record"]
    def prepare(self,record=None):
        return handoff.prepare(self.bank,record or self.record,self.path,now=END+1,expires_at=END+100)
    def test_independent_review_and_receipt(self):
        package=self.prepare()
        reviewer,owner=Ed25519PrivateKey.generate(),Ed25519PrivateKey.generate()
        r=handoff.accept(self.bank,package["document"],reviewer_key=reviewer.public_key().public_bytes_raw(),
            owner_key=owner.public_key().public_bytes_raw(),
            reviewer_signature=reviewer.sign(bytes.fromhex(package["reviewer_signing_bytes_hex"])),
            owner_signature=owner.sign(bytes.fromhex(package["owner_signing_bytes_hex"])),now=END+2)
        self.assertTrue(r["dataset_preparation_approved"])
        self.assertFalse(r["training_approved"])
        self.assertTrue(self.bank.read(r["receipt_sha256"]))
    def test_archive_substitution(self):
        self.path.write_bytes(b"wrong archive")
        with self.assertRaises(PermissionError):
            self.prepare()
    def test_receipt_substitution(self):
        bad=[dict(x) for x in self.receipts]
        bad[0]["sha256"]="0"*64
        record=a.register_archive(self.bank,self.path,source_commit="a"*40,created_at=END,
            receipts=bad)["assets"]["XBTUSD"]["record"]
        with self.assertRaises(PermissionError):
            self.prepare(record)
