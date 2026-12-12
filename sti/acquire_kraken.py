"""Explicit offline research acquisition. Never run from a learner timer.

Downloads the publisher's five-part archive only with an explicit byte budget.
No private endpoints, credentials, arbitrary URLs or production paths.
Full archive includes reserved dates; only eligible hourly rows enter STI.
"""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request
from contextlib import closing
from .history import START,END,MAX_BYTES,inspect_csv,coverage
from .knowledge import KnowledgeBank,canonical,digest,COMMIT

BASE="https://assets.kraken.com/marketing/institutions/"
PARTS=tuple("Kraken_OHLCVT_Full.zip.part%02d"%i for i in range(5))
PUBLISHED_SHA="bc273e9027470b07d790a7fa4df9bb43f0dfc527c20c6ecae48402e123e7b1c7"
SOURCE_PAGE="https://support.kraken.com/articles/360047124832"
MAX_DOWNLOAD=12*1024**3
MEMBERS={"XBTUSD_60.csv":"XBTUSD","ETHUSD_60.csv":"ETHUSD"}
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("Archive redirects forbidden")

def download(output,*,budget):
    if type(budget) is not int or not 1<=budget<=MAX_DOWNLOAD:
        raise ValueError("Explicit bounded download budget required")
    opener=build_opener(ProxyHandler({}),NoRedirect())
    h=hashlib.sha256()
    total=0
    receipts=[]
    with output.open("xb") as f:
        for name in PARTS:
            part=hashlib.sha256()
            count=0
            with opener.open(Request(BASE+name,headers={"Accept-Encoding":"identity","User-Agent":"Swayz-STI-research/1"}),timeout=30) as response:
                if response.status!=200 or response.geturl()!=BASE+name:
                    raise ValueError("Unexpected archive response")
                if response.headers.get("Content-Encoding","identity")!="identity":
                    raise ValueError("Unexpected encoding")
                length=response.headers.get("Content-Length")
                if length is not None and int(length)>budget-total:
                    raise ValueError("Download exceeds approved budget")
                for block in iter(lambda:response.read(1024*1024),b""):
                    total+=len(block)
                    count+=len(block)
                    if total>budget:
                        raise ValueError("Download exceeds approved budget")
                    f.write(block)
                    h.update(block)
                    part.update(block)
                if count==0 or (length is not None and count!=int(length)):
                    raise ValueError("Incomplete archive part")
            receipts.append({"url":BASE+name,"bytes":count,"sha256":part.hexdigest()})
        f.flush()
        os.fsync(f.fileno())
    if h.hexdigest()!=PUBLISHED_SHA:
        raise ValueError("Publisher archive checksum mismatch")
    return receipts

def archive_digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def eligible_members(path):
    result={}
    with zipfile.ZipFile(path) as z:
        members={}
        for info in z.infolist():
            name=PurePosixPath(info.filename).name
            if name not in MEMBERS:
                continue
            if name in members or info.is_dir() or info.flag_bits&1 or info.file_size>16*1024*1024:
                raise ValueError("Ambiguous, encrypted or oversized member")
            members[name]=info
        if set(members)!=set(MEMBERS):
            raise ValueError("Expected exactly one hourly member per asset")
        for name,info in members.items():
            selected=bytearray()
            previous=-1
            with z.open(info) as stream:
                for line in iter(lambda:stream.readline(4097),b""):
                    if len(line)>4096:
                        raise ValueError("Oversized CSV line")
                    at=int(line.split(b",",1)[0])
                    if at<=previous:
                        raise ValueError("Unordered source member")
                    previous=at
                    if START<=at and at+3600<=END:
                        selected.extend(line)
                        if len(selected)>MAX_BYTES:
                            raise ValueError("Eligible CSV exceeds limit")
            raw=bytes(selected)
            result[MEMBERS[name]]=(name,raw,coverage(inspect_csv(raw)))
    return result

def register_archive(bank,path,*,source_commit,created_at,receipts):
    if (not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit)
            or type(created_at) is not int or created_at<END
            or archive_digest(path)!=PUBLISHED_SHA):
        raise ValueError("Publisher archive verification required")
    selected=eligible_members(path)
    if archive_digest(path)!=PUBLISHED_SHA:
        raise ValueError("Archive changed during extraction")
    report={}
    bank.db.execute("BEGIN IMMEDIATE")
    try:
        for pair,(member,raw,stats) in sorted(selected.items()):
            provenance={"source":"kraken_ohlcvt","source_page":SOURCE_PAGE,
                "publisher_archive_sha256":PUBLISHED_SHA,"publisher_checksum_matched":True,
                "member":member,"pair":pair,"interval_seconds":3600,"raw_sha256":digest(raw),
                "parts":receipts,"source_authenticity_verified":False,
                "historical_availability_assumed":True,"training_approved":False,
                "frozen_experiment":False,"development_only":True,"coverage":stats}
            data=bank.put(raw)
            proof=bank.put(canonical(provenance))
            record=bank.register(kind="market_evidence",source_commit=source_commit,
                created_at=created_at,parents=[],artifacts=[data,proof],metadata=provenance)
            report[pair]={"record":record,"coverage":stats}
        bank.db.execute("COMMIT")
    except BaseException:
        bank.db.execute("ROLLBACK")
        raise
    return {"assets":report,"training_approved":False,"execution_authorised":False}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--research-root",type=Path,required=True)
    parser.add_argument("--source-commit",required=True)
    parser.add_argument("--download-budget-bytes",type=int,required=True)
    args=parser.parse_args()
    if os.geteuid()==0:
        parser.error("Dedicated non-root research user required")
    if not 1<=args.download_budget_bytes<=MAX_DOWNLOAD:
        parser.error("Invalid explicit download budget")
    with closing(KnowledgeBank(args.research_root)) as bank:
        if shutil.disk_usage(bank.root).free<args.download_budget_bytes+2*1024**3:
            parser.error("Insufficient disk reserve")
        with tempfile.TemporaryDirectory(prefix="archive-",dir=bank.root) as temp:
            path=Path(temp)/"full.zip"
            receipts=download(path,budget=args.download_budget_bytes)
            print(json.dumps(register_archive(bank,path,source_commit=args.source_commit,
                created_at=int(time.time()),receipts=receipts),sort_keys=True))

if __name__=="__main__":
    main()
