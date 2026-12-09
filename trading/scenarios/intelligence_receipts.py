"""Prospective research choice receipts. Local audit evidence, not trusted timestamping."""
import hashlib
import json
import time
from . import intelligence_evidence as evidence
from . import intelligence_decision as decision
from . import intelligence_registry as registry


def setup(db):
    registry.setup(db)
    db.execute("""CREATE TABLE IF NOT EXISTS intelligence_receipts(
        seq INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL,
        payload TEXT NOT NULL, digest TEXT NOT NULL)""")
    for action in ("UPDATE","DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS intelligence_receipts_{action.lower()}_guard
            BEFORE {action} ON intelligence_receipts BEGIN
            SELECT RAISE(ABORT,'append-only receipt'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS intelligence_receipts_duplicate_guard
        BEFORE INSERT ON intelligence_receipts WHEN EXISTS(
        SELECT 1 FROM intelligence_receipts WHERE seq=NEW.seq)
        BEGIN SELECT RAISE(ABORT,'duplicate receipt'); END""")


def record(db, seq, clock=time.time, require_publication=False):
    """No backfill: called during capture, with a second clock check after inference."""
    row=db.execute("SELECT observed_at,payload,digest FROM intelligence_inputs WHERE seq=?",(seq,)).fetchone()
    if row is None or db.execute("SELECT 1 FROM intelligence_receipts WHERE seq=?",(seq,)).fetchone():
        return False
    captured,raw,digest=row
    inputs=json.loads(raw)
    if hashlib.sha256(evidence.canonical([seq,captured,inputs]).encode()).hexdigest()!=digest:
        raise ValueError("input digest mismatch")
    now=int(clock())
    if not inputs["issued"]<=captured<=now<inputs["entry"]<inputs["due"]:
        return False
    if require_publication:
        found=db.execute("""SELECT m.model_id,m.cutoff,m.artifact FROM intelligence_models m
            JOIN intelligence_publications p USING(model_id)
            WHERE m.scope=? AND m.cutoff<? AND p.published_at<?
            ORDER BY m.cutoff DESC LIMIT 1""",
            (inputs["scope"],inputs["issued"],inputs["issued"])).fetchone()
    else:
        found=db.execute("""SELECT model_id,cutoff,artifact FROM intelligence_models
            WHERE scope=? AND cutoff<? ORDER BY cutoff DESC LIMIT 1""",
            (inputs["scope"],inputs["issued"])).fetchone()
    identity=None
    if found:
        identity,cutoff,raw_model=found
        model=registry.load(raw_model)
        if model["model_id"]!=identity or model["cutoff"]!=cutoff or model["scope"]!=inputs["scope"]:
            raise ValueError("model metadata mismatch")
        if model.get("boosting") is not None:
            choice=decision.choose(model["boosting"],dict(seq=seq,inputs=inputs,captured_at=captured))
        else:
            choice=dict(action="cash",reasons={"all":"no_decision_model"},conditional_scores={})
    else:
        choice=dict(action="cash",reasons={"all":"no_mature_model"},conditional_scores={})
    finished=int(clock())
    if not now<=finished<inputs["entry"]:
        return False
    evidence.append(db,"intelligence_receipts",seq,finished,
        dict(input_digest=digest,model_id=identity,choice=choice,policy="fixed-shadow-v1",
             promotion_eligible=False))
    return True


def report(db,as_of):
    """Evaluate recorded choices only; retain unpriced outcomes and pending receipts."""
    counts=dict(enter=0,delay=0,cash=0)
    outcomes=dict(win=0,loss=0,flat=0,unpriced=0,pending=0)
    no_model=0
    for seq,at,raw,digest,captured,inputs_raw,input_hash,out_at,out_raw,out_hash in db.execute("""
        SELECT r.seq,r.observed_at,r.payload,r.digest,i.observed_at,i.payload,i.digest,
        o.observed_at,o.payload,o.digest FROM intelligence_receipts r
        JOIN intelligence_inputs i USING(seq)
        LEFT JOIN intelligence_outcomes o ON o.seq=r.seq AND o.observed_at<=?
        WHERE r.observed_at<=? ORDER BY r.seq""",(as_of,as_of)):
        receipt,inputs=json.loads(raw),json.loads(inputs_raw)
        for stamp,data,h in ((at,receipt,digest),(captured,inputs,input_hash)):
            if hashlib.sha256(evidence.canonical([seq,stamp,data]).encode()).hexdigest()!=h:
                raise ValueError("receipt evidence digest mismatch")
        if receipt["input_digest"]!=input_hash or not inputs["issued"]<=captured<=at<inputs["entry"]<inputs["due"]:
            raise ValueError("invalid receipt chronology")
        action=receipt["choice"]["action"]
        counts[action]+=1
        no_model+=int(receipt["model_id"] is None)
        if out_raw is None:
            outcomes["pending"]+=1
            continue
        output=json.loads(out_raw)
        if out_at<inputs["due"] or hashlib.sha256(evidence.canonical([seq,out_at,output]).encode()).hexdigest()!=out_hash:
            raise ValueError("invalid outcome evidence")
        net=0. if action=="cash" else output["actions"][action]["net_bps"]
        outcomes["unpriced" if net is None else "win" if net>0 else "loss" if net<0 else "flat"]+=1
    return dict(decisions=counts,outcomes=outcomes,no_model=no_model,
                overlapping_windows_possible=True,portfolio_pnl=False,
                promotion_eligible=False)
