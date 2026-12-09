"""Read-only adapter for finalized collector trade CSV gzip files.

Requires explicitly declared side convention and independent coverage manifest.
File naming or absence of prints does not establish continuous coverage.
Never authenticates account fills or writes to collector storage.
"""
import csv
import gzip
import hashlib
import io
import re
from pathlib import Path
from .intelligence_fee_tiers import number
from .intelligence_passive_prints import assess

NAME=re.compile(r"(coinbase|kraken)-([0-9]+)-([0-9a-f]{8}|[0-9a-f]{32})-([0-9]+)\.trades\.csv\.gz")
MAX_BYTES=16*1024*1024
MAX_ROWS=250000


def load_segment(directory,manifest,as_of):
    name=manifest["filename"]
    m=NAME.fullmatch(name)
    if not m:
        raise ValueError("requires sequenced finalized trade archive")
    venue,start,connection,seq=m.groups()
    start,seq=int(start),int(seq)
    if (venue,start,connection,seq)!=(manifest["venue"],manifest["start_us"],manifest["connection"],manifest["sequence"]):
        raise ValueError("segment identity mismatch")
    end,observed=manifest["end_us"],manifest["observed_us"]
    if not all(type(x) is int for x in (end,observed,as_of)) or not start<end<=observed<=as_of:
        raise ValueError("invalid segment clocks")
    convention=manifest.get("side_convention")
    if convention not in ("aggressor","maker") or not manifest.get("side_evidence_ref"):
        raise ValueError("unverified side convention")
    if not manifest.get("coverage_evidence_ref") or manifest.get("complete") is not True:
        raise ValueError("missing declared coverage")
    root=Path(directory).resolve()
    path=root/name
    if path.is_symlink() or path.resolve().parent!=root:
        raise ValueError("invalid archive path")
    with path.open("rb") as f:
        compressed=f.read(MAX_BYTES+1)
    if len(compressed)>MAX_BYTES:
        raise ValueError("compressed archive too large")
    sha=hashlib.sha256(compressed).hexdigest()
    if sha!=manifest["sha256"]:
        raise ValueError("archive digest mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("expanded archive too large")
    rows=csv.DictReader(io.StringIO(raw.decode("utf-8")))
    required={"exchange","symbol","local_timestamp","price","amount"}
    fields=set(rows.fieldnames or [])
    if not required.issubset(fields):
        raise ValueError("unsupported trade CSV schema")
    if {"trade_id","aggressor_side"}.issubset(fields):
        if convention!="aggressor":
            raise ValueError("normalized collector schema requires aggressor convention")
        id_field,side_field="trade_id","aggressor_side"
    elif {"id","side"}.issubset(fields):
        id_field,side_field="id","side"
    else:
        raise ValueError("unsupported trade CSV schema")
    result=[]
    last=start
    for idx,row in enumerate(rows):
        if idx>=MAX_ROWS:
            raise ValueError("trade row limit")
        at=int(row["local_timestamp"])
        if not start<=at<end or at<last:
            raise ValueError("invalid receipt chronology")
        last=at
        symbol=row["symbol"].replace("/","-")
        if row["exchange"]!=venue or symbol!=("BTC-USD" if venue=="coinbase" else "XBT-USD"):
            raise ValueError("unexpected trade identity")
        price,qty=map(number,(row["price"],row["amount"]))
        side=row[side_field]
        if price<=0 or qty<=0 or side not in ("buy","sell","") or not row[id_field]:
            raise ValueError("invalid trade record")
        if not side:
            side="unknown"
        elif convention=="maker":
            side="sell" if side=="buy" else "buy"
        result.append(dict(venue=venue,pair="BTC-USD",population="paper",
            trade_id=row[id_field],received_us=at,observed_us=observed,
            price=str(price),quantity=str(qty),aggressor_side=side,
            evidence_ref=sha+":"+str(idx+2)))
    return result


def evaluate(directory,order,manifests,as_of):
    """Contiguous declared segments only; no inferred gaps or zero fills."""
    if order.get("population")!="paper":
        raise ValueError("collector adapter requires paper population")
    start,end=order["arrival_us"],order["deadline_us"]
    selected=sorted((m for m in manifests if m["venue"]==order["venue"]
        and m["start_us"]<end and m["end_us"]>start),key=lambda m:m["start_us"])
    if not selected or selected[0]["start_us"]>start or selected[-1]["end_us"]<end:
        return dict(state="coverage_unknown",actual_fill_verified=False)
    for a,b in zip(selected,selected[1:]):
        if (a["end_us"]!=b["start_us"] or a["connection"]!=b["connection"]
            or a["sequence"]+1!=b["sequence"] or a["side_convention"]!=b["side_convention"]):
            return dict(state="coverage_unknown",actual_fill_verified=False)
    if any(m["observed_us"]>as_of for m in selected):
        return dict(state="pending",actual_fill_verified=False)
    if len(selected)>24:
        raise ValueError("too many archive segments")
    prints=[]
    for m in selected:
        prints.extend(load_segment(directory,m,as_of))
        if len(prints)>MAX_ROWS:
            raise ValueError("combined trade row limit")
    coverage=dict(venue=order["venue"],pair=order["pair"],population="paper",
        start_us=selected[0]["start_us"],end_us=selected[-1]["end_us"],
        observed_us=max(m["observed_us"] for m in selected),complete=True,
        evidence_ref=";".join(m["sha256"] for m in selected))
    return assess(order,prints,coverage,as_of)
