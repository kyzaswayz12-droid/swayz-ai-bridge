"""Build candidate local receipt coverage manifests from finalized rotations.

Requires matching collector rotation journal records and paired book/trade files.
Local continuity is not proof of exchange-wide trade completeness. No journal
access, network calls, collector writes or service changes.
"""
import csv
import gzip
import hashlib
import io
from pathlib import Path
from .intelligence_collector_print_adapter import NAME, MAX_BYTES, MAX_ROWS
from .intelligence_evidence import canonical


def inspect_file(root,name,expected_fields):
    p=root/name
    if p.is_symlink() or p.resolve().parent!=root:
        raise ValueError("unsafe collector path")
    with p.open("rb") as f:
        data=f.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES:
        raise ValueError("compressed archive limit")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("expanded archive limit")
    reader=csv.DictReader(io.StringIO(raw.decode("utf-8")))
    if tuple(reader.fieldnames or ())!=tuple(expected_fields):
        raise ValueError("collector schema mismatch")
    n=0
    first=last=None
    for row in reader:
        n+=1
        if n>MAX_ROWS:
            raise ValueError("row limit")
        at=int(row["local_timestamp"])
        if last is not None and at<last:
            raise ValueError("receipt clock regression")
        if first is None:
            first=at
        last=at
    return dict(sha256=hashlib.sha256(data).hexdigest(),rows=n,first=first,last=last)


def candidate(directory,filename,next_filename,rotation_record,observed_us):
    from trading.live_market_capture import BOOK_FIELDS, TRADE_FIELDS
    a,b=NAME.fullmatch(filename),NAME.fullmatch(next_filename)
    if a is None or b is None:
        raise ValueError("requires finalized sequenced archives")
    v,start,connection,seq=a.groups()
    nv,end,nc,ns=b.groups()
    start,end,seq,ns=map(int,(start,end,seq,ns))
    if v!=nv or connection!=nc or ns!=seq+1 or not start<end:
        raise ValueError("noncontiguous collector rotation")
    if type(observed_us) is not int or observed_us<end:
        raise ValueError("invalid observation clock")
    session=filename.removesuffix(".trades.csv.gz")
    if rotation_record.get("venue")!=v or rotation_record.get("session")!=session or rotation_record.get("reason")!="rotation":
        raise ValueError("missing matching rotation record")
    root=Path(directory).resolve()
    trade=inspect_file(root,filename,TRADE_FIELDS)
    book=inspect_file(root,filename.replace(".trades.",".book."),BOOK_FIELDS)
    following=inspect_file(root,next_filename.replace(".trades.",".book."),BOOK_FIELDS)
    # The following finalized trade file must exist, too. It is not used to
    # extend the interval being declared.
    inspect_file(root,next_filename,TRADE_FIELDS)
    if trade["rows"]!=rotation_record.get("trade_rows") or book["rows"]!=rotation_record.get("book_rows"):
        raise ValueError("collector row count mismatch")
    if not book["rows"] or book["first"]!=start or book["last"]>=end or following["first"]!=end:
        raise ValueError("book rotation boundary mismatch")
    if trade["rows"] and not start<=trade["first"]<=trade["last"]<end:
        raise ValueError("trade outside rotation interval")
    ref=hashlib.sha256(canonical([rotation_record,book["sha256"],following["sha256"]]).encode()).hexdigest()
    return dict(filename=filename,venue=v,start_us=start,end_us=end,connection=connection,
        sequence=seq,observed_us=observed_us,sha256=trade["sha256"],
        side_convention="aggressor",side_evidence_ref="normalized_collector_TRADE_FIELDS",
        coverage_evidence_ref=ref,complete=False,local_rotation_checks_passed=True,
        exchange_completeness_verified=False,journal_authenticity_verified=False,
        state="candidate_requires_coverage_approval",training_eligible=False)
