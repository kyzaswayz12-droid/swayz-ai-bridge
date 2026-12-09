"""Read-only risk diagnostics on prospective, digest-checked paper evidence.

Select non-overlapping registered windows before inspecting outcomes, including
unsettled inputs. No compounded portfolio or annualised Sharpe claims.
"""
import hashlib
import json
import math
from collections import defaultdict
from .intelligence_evidence import canonical
from .intelligence_economics import economic_label


def metrics(values):
    n=len(values)
    if not n:
        return dict(priced=0,mean_bps=None,downside_rms_bps=None,
                    profit_factor=None,longest_loss_streak=None,worst_bps=None)
    if not all(math.isfinite(v) for v in values):
        raise ValueError("nonfinite return")
    wins=sum(v>0 for v in values)
    losses=sum(v<0 for v in values)
    positive=sum(max(0,v) for v in values)
    negative=sum(max(0,-v) for v in values)
    streak=longest=0
    for v in values:
        streak=streak+1 if v<0 else 0
        longest=max(longest,streak)
    return dict(priced=n,wins=wins,losses=losses,flat=n-wins-losses,
        mean_bps=sum(values)/n,downside_rms_bps=math.sqrt(sum(min(0,v)**2 for v in values)/n),
        profit_factor=positive/negative if negative else None,
        worst_bps=min(values),longest_loss_streak=longest)


def report(db,as_of):
    if type(as_of) is not int or db.execute("PRAGMA query_only").fetchone()[0]!=1:
        raise ValueError("requires query-only ledger and integer as-of")
    groups=defaultdict(list)
    # Include unsettled rows; selection must not depend on later label availability.
    for seq,at,raw,digest,settled,out,oh in db.execute("""SELECT i.seq,i.observed_at,i.payload,i.digest,
        o.observed_at,o.payload,o.digest FROM intelligence_inputs i
        LEFT JOIN intelligence_outcomes o ON i.seq=o.seq AND o.observed_at<=?
        WHERE i.observed_at<=? ORDER BY i.observed_at,i.seq""",(as_of,as_of)):
        p=json.loads(raw)
        if hashlib.sha256(canonical([seq,at,p]).encode()).hexdigest()!=digest:
            raise ValueError("input digest mismatch")
        if not p["issued"]<=at<p["entry"]<p["due"]:
            raise ValueError("invalid input chronology")
        label=None
        if out is not None:
            label=json.loads(out)
            if hashlib.sha256(canonical([seq,settled,label]).encode()).hexdigest()!=oh:
                raise ValueError("outcome digest mismatch")
            if settled<p["due"]:
                raise ValueError("invalid outcome chronology")
        groups[p["scope"]].append((p["issued"],p["due"],seq,label))
    result={}
    for scope,rows in groups.items():
        end=None
        selected=[]
        for start,due,seq,label in sorted(rows,key=lambda x:(x[0],x[2])):
            if end is not None and start<end:
                continue
            selected.append((due,label))
            end=due
        actions={}
        for action in ("enter","delay"):
            vals=[]
            pending=unpriced=0
            for due,label in selected:
                if label is None:
                    pending+=1
                    vals.append(None)
                    continue
                v=economic_label(label["actions"][action],label["simulated_per_side_fee_bps"])["net_bps"]
                if v is None:
                    unpriced+=1
                vals.append(v)
            priced=[v for v in vals if v is not None]
            m=metrics(priced)
            # Unknown intervals interrupt streaks; do not assert consecutive losses across gaps.
            streak=longest=0
            for v in vals:
                streak=streak+1 if v is not None and v<0 else 0
                longest=max(longest,streak)
            m.update(longest_loss_streak=longest if priced else None,pending=pending,
                unpriced=unpriced,selected=len(selected),coverage=len(priced)/len(selected))
            actions[action]=m
        result[scope]=dict(captured=len(rows),selected=len(selected),
            overlap_excluded=len(rows)-len(selected),actions=actions)
    return dict(as_of=as_of,groups=result,mode="prospective_paper_risk_diagnostics",
        fee_provenance="configured_paper_rates_only",portfolio_pnl=False,
        mark_to_market=False,independence_proven=False,training_eligible=False,
        promotion_eligible=False)
