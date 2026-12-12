import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sti import acquire_kraken as a,history_approval as h
from sti.history import START,END,INTERVAL
from sti.knowledge import KnowledgeBank,canonical,digest

class ApprovalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name).resolve()
        self.bank=KnowledgeBank(root/"sti-research")
        self.addCleanup(self.bank.close)
        path=root/"full.zip"
        raw="".join(f"{START+i*INTERVAL},{100+i},{101+i},{99+i},{100+i},10,3\n" for i in range(200))
        with zipfile.ZipFile(path,"w") as z:
            for member in a.MEMBERS:
                z.writestr(member,raw)
        sha=digest(path.read_bytes())
        for module in (a,h):
            p=patch.object(module,"PUBLISHED_SHA",sha)
            p.start()
            self.addCleanup(p.stop)
        receipts=[{"url":a.BASE+p,"bytes":1,"sha256":"b"*64} for p in a.PARTS]
        result=a.register_archive(self.bank,path,source_commit="a"*40,created_at=END,receipts=receipts)
        self.record=result["assets"]["XBTUSD"]["record"]
        self.doc={"version":1,"review":h.review(self.bank,self.record),
            "issued_at":END+1,"expires_at":END+100,"decision":"approve_research_dataset_preparation"}
        self.reviewer=Ed25519PrivateKey.generate()
        self.owner=Ed25519PrivateKey.generate()
    def verify(self,doc=None,sign_doc=None,now=END+2,same=False):
        doc=self.doc if doc is None else doc
        original=doc if sign_doc is None else sign_doc
        owner=self.reviewer if same else self.owner
        return h.verify_approval(self.bank,doc,reviewer_key=self.reviewer.public_key().public_bytes_raw(),
            owner_key=owner.public_key().public_bytes_raw(),
            reviewer_signature=self.reviewer.sign(h.DOMAIN+b"reviewer\0"+canonical(original)),
            owner_signature=owner.sign(h.DOMAIN+b"owner\0"+canonical(original)),now=now)
    def test_dual_approval(self):
        result=self.verify()
        self.assertTrue(result["dataset_preparation_approved"])
        self.assertFalse(result["training_approved"])
        self.assertFalse(result["execution_authorised"])
    def test_same_key_rejected(self):
        with self.assertRaises(PermissionError):
            self.verify(same=True)
    def test_expiry(self):
        with self.assertRaises(PermissionError):
            self.verify(now=END+100)
    def test_substitution(self):
        bad={**self.doc,"review":{**self.doc["review"],"pair":"ETHUSD"}}
        with self.assertRaises(PermissionError):
            self.verify(bad)
    def test_signature_tamper(self):
        bad={**self.doc,"expires_at":END+99}
        with self.assertRaises(PermissionError):
            self.verify(bad,sign_doc=self.doc)
    def test_frozen_record(self):
        original=self.bank.get(self.record)
        key=self.bank.register(kind="market_evidence",source_commit="a"*40,created_at=END,
            parents=[],artifacts=original["artifacts"],metadata={**original["metadata"],"frozen_experiment":True})
        with self.assertRaises(PermissionError):
            h.review(self.bank,key)
