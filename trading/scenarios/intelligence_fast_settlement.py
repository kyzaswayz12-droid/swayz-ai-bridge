"""Import settled observer lessons into independent prospective capture ledger.

Both source ledgers remain read-only. Never substitute an original scenario
outcome for the observer's separate enter/delay comparison.
"""
import hashlib
import json
import time
from . import intelligence_evidence as evidence
from . import intelligence_fast_capture as fast


def tick(source, observer, dst, clock=time.time, limit=1000):
    if len({id(source),id(observer),id(dst)})!=3 or type(limit) is not int or not 1<=limit<=1000:
        raise ValueError("invalid settlement configuration")
    if any(db.execute("PRAGMA query_only").fetchone()[0]!=1 for db in (source,observer)):
        raise ValueError("both sources must be query-only")
    fast.setup(dst)
    counts=dict(scanned=0,settled=0,pending=0,mismatch=0)
    # Rotate pending scans so missing early lessons do not starve later rows.
    with dst:
        dst.execute("BEGIN IMMEDIATE")
        latched=dst.execute("SELECT reason FROM fast_capture_fault WHERE id=1").fetchone()
        if latched:
            return dict(counts,state="source_fault",fault=latched[0],promotion_eligible=False)
        dst.execute("CREATE TABLE IF NOT EXISTS settlement_scan(id INTEGER PRIMARY KEY CHECK(id=1),cursor INTEGER NOT NULL)")
        cursor=dst.execute("SELECT cursor FROM settlement_scan WHERE id=1").fetchone()
        cursor=cursor[0] if cursor else 0
        pending=dst.execute("""SELECT i.seq,i.observed_at,i.payload,i.digest
            FROM intelligence_inputs i LEFT JOIN intelligence_outcomes o USING(seq)
            WHERE o.seq IS NULL AND i.seq>? ORDER BY i.seq LIMIT ?""",(cursor,limit)).fetchall()
        for seq,captured,raw,digest in pending:
            cursor=seq
            counts["scanned"]+=1
            inputs=json.loads(raw)
            if hashlib.sha256(evidence.canonical([seq,captured,inputs]).encode()).hexdigest()!=digest:
                raise ValueError("captured input digest mismatch")
            original=source.execute("SELECT * FROM decisions WHERE seq=?",(seq,)).fetchone()
            if original is None:
                counts["mismatch"]+=1
                continue
            expected={k:original[k] for k in ("sid","scope","issued","entry","due","event")}
            expected.update({k:json.loads(original[k]) for k in ("features","plan","prediction")})
            expected.update(candidate=original["candidate"],incumbent=original["incumbent"])
            if evidence.canonical(expected)!=raw:
                counts["mismatch"]+=1
                continue
            trial=observer.execute("""SELECT t.*,l.detail FROM trials t JOIN trade_lessons l USING(seq)
                WHERE t.seq=? AND t.result IS NOT NULL AND l.detail IS NOT NULL""",(seq,)).fetchone()
            if trial is None:
                counts["pending"]+=1
                continue
            plan=inputs["plan"]
            venue=plan.get("venue") or (plan.get("policy") if plan.get("actions",{}).get("policy")=="enter" else plan.get("comparator"))
            if (any(trial[k]!=inputs[k] for k in ("sid","scope","issued","entry","due"))
                or trial["venue"]!=venue or trial["quantity"]!=plan["quantity"]
                or trial["fee"]!=plan["fees"][venue]
                or json.loads(trial["context"]).get("original_event")!=inputs["event"]):
                counts["mismatch"]+=1
                continue
            now=int(clock())
            result=json.loads(trial["result"])
            if result["learned_at"]>now:
                counts["pending"]+=1
                continue
            if evidence.settle(dst,seq,now,result,json.loads(trial["detail"]),trial["fee"]):
                counts["settled"]+=1
        dst.execute("INSERT OR REPLACE INTO settlement_scan VALUES(1,?)",(cursor if len(pending)==limit else 0,))
    return dict(counts,fee_provenance="configured_paper_rates_only",promotion_eligible=False)
