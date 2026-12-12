"""Append-only research metadata and content-addressed evidence.

No import of the production learner, exchange adapters or provider clients.
Use a newly created, separately owned research directory. Not a backup system.
"""
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

SHA=re.compile(r"[0-9a-f]{64}")
COMMIT=re.compile(r"[0-9a-f]{40}")
KINDS={"market_evidence","dataset","experiment","model","evaluation","research_finding"}
PARENTS={"market_evidence":set(),"dataset":{"market_evidence"},
         "experiment":{"dataset"},"model":{"experiment"},
         "evaluation":{"model","dataset"},"research_finding":{"evaluation"}}
MAX_BYTES=16*1024*1024

def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def digest(value):
    return hashlib.sha256(value).hexdigest()

class KnowledgeBank:
    def __init__(self,root):
        root=Path(root)
        if not root.is_absolute() or root.name!="sti-research" or root.resolve()!=root:
            raise ValueError("Dedicated absolute sti-research directory required")
        root.mkdir(mode=0o700,parents=False,exist_ok=True)
        if root.stat().st_uid!=os.getuid() or root.stat().st_mode&0o077:
            raise PermissionError("Private research directory required")
        self.root=root
        dbpath=root/"knowledge.sqlite3"
        if dbpath.is_symlink() or (dbpath.exists() and (not dbpath.is_file() or dbpath.stat().st_nlink!=1 or dbpath.stat().st_uid!=os.getuid() or dbpath.stat().st_mode&0o077)):
            raise PermissionError("Unsafe knowledge database")
        fd=os.open(dbpath,os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
        os.close(fd)
        self.db=sqlite3.connect(dbpath,isolation_level=None,timeout=10)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS evidence(
            sha256 TEXT PRIMARY KEY, content BLOB NOT NULL, size INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS records(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, document BLOB NOT NULL);
          CREATE TRIGGER IF NOT EXISTS evidence_no_update BEFORE UPDATE ON evidence
            BEGIN SELECT RAISE(ABORT,'append only'); END;
          CREATE TRIGGER IF NOT EXISTS evidence_no_delete BEFORE DELETE ON evidence
            BEGIN SELECT RAISE(ABORT,'append only'); END;
          CREATE TRIGGER IF NOT EXISTS records_no_update BEFORE UPDATE ON records
            BEGIN SELECT RAISE(ABORT,'append only'); END;
          CREATE TRIGGER IF NOT EXISTS records_no_delete BEFORE DELETE ON records
            BEGIN SELECT RAISE(ABORT,'append only'); END;
        """)

    def put(self,content):
        if not isinstance(content,bytes) or not 0<len(content)<=MAX_BYTES:
            raise ValueError("Evidence must be bounded nonempty bytes")
        sha=digest(content)
        self.db.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?)",(sha,content,len(content)))
        if self.read(sha)!=content:
            raise ValueError("Evidence integrity mismatch")
        return sha

    def read(self,sha):
        if not isinstance(sha,str) or not SHA.fullmatch(sha):
            raise ValueError("Invalid evidence digest")
        row=self.db.execute("SELECT content,size FROM evidence WHERE sha256=?",(sha,)).fetchone()
        if row is None or len(row[0])!=row[1] or digest(row[0])!=sha:
            raise ValueError("Missing or corrupt evidence")
        return row[0]

    def get(self,key):
        row=self.db.execute("SELECT kind,document FROM records WHERE id=?",(key,)).fetchone()
        if row is None or digest(row[1])!=key:
            raise ValueError("Missing or corrupt record")
        doc=json.loads(row[1])
        if doc["kind"]!=row[0]:
            raise ValueError("Record kind mismatch")
        return doc

    def register(self,*,kind,source_commit,created_at,parents,artifacts,metadata):
        if (kind not in KINDS or not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit)
                or type(created_at) is not int or created_at<=0
                or not isinstance(parents,list) or not isinstance(artifacts,list)
                or not isinstance(metadata,dict) or not artifacts
                or not all(isinstance(x,str) and SHA.fullmatch(x) for x in parents+artifacts)
                or len(set(parents))!=len(parents) or len(set(artifacts))!=len(artifacts)):
            raise ValueError("Invalid provenance")
        for sha in artifacts:
            self.read(sha)
        docs=[self.get(p) for p in parents]
        if {d["kind"] for d in docs}!=PARENTS[kind] or any(d["created_at"]>created_at for d in docs):
            raise ValueError("Invalid lineage or chronology")
        doc={"version":1,"kind":kind,"source_commit":source_commit,"created_at":created_at,
             "parents":sorted(parents),"artifacts":sorted(artifacts),"metadata":metadata,
             "authority":"research_only","execution_authorised":False}
        raw=canonical(doc)
        if len(raw)>65536:
            raise ValueError("Metadata too large")
        key=digest(raw)
        self.db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?)",(key,kind,raw))
        return key

    def summary(self):
        return {"records":dict(self.db.execute("SELECT kind,count(*) FROM records GROUP BY kind")),
                "evidence_bytes":self.db.execute("SELECT coalesce(sum(size),0) FROM evidence").fetchone()[0],
                "authority":"research_only","execution_authorised":False}

    def close(self):
        self.db.close()
