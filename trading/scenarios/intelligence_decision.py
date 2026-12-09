"""Fixed shadow decision experiment, not an execution or promotion policy.

Choices depend only on frozen model and original inputs. Conditional returns
are not unconditional expected P&L; failed or unpriced chosen actions remain
unpriced. No portfolio compounding or position allocation.
"""
import math
import numpy as np
from . import intelligence_ml as ml
from . import intelligence_forest as forest

METHODS=("linear","forest","boosting")
# Fixed exploratory thresholds; not registered promotion requirements.
MIN_EXECUTION=.8
MIN_PROFIT=.55
MIN_NET_BPS=5.


def forecast(model, row, action, name):
    fitted=model["models"].get(action,{}).get(name)
    if fitted is None:
        return None
    linear=fitted["linear"]
    if not any(ml.value(row,k) is not None for k in linear["keys"]):
        return None
    x=ml.design([row],linear["keys"],linear["means"],linear["scales"])[0]
    a=float(x@np.asarray(linear["weights"]))
    b=float(np.mean([forest.predict_tree(t,x[1:]) for t in fitted["forest"]]))
    c=fitted["start"]+model["rate"]*sum(forest.predict_tree(t,x[1:]) for t in fitted["trees"])
    if linear["kind"]=="logistic":
        a=float(ml.sigmoid(a))
        c=float(np.clip(c,0,1))
    elif name==ml.TARGETS[3]:
        a,c=max(0.,a),max(0.,c)
    vals=(a,b,c)
    return dict(zip(METHODS,vals)) if all(math.isfinite(v) for v in vals) else None


def choose(model,row):
    if (row["inputs"]["issued"]<=model["cutoff"] or
        row["captured_at"]<=model["cutoff"] or row["inputs"]["scope"]!=model["scope"]):
        raise ValueError("invalid shadow decision chronology or scope")
    candidates={}
    reasons={}
    for action in ("enter","delay"):
        p,q,g,d=[forecast(model,row,action,name) for name in ml.TARGETS]
        if any(x is None for x in (p,q,g,d)):
            reasons[action]="missing_forecast"
        elif min(p.values())<MIN_EXECUTION:
            reasons[action]="execution_probability"
        elif min(q.values())<MIN_PROFIT:
            reasons[action]="profit_probability"
        elif min(g.values())<MIN_NET_BPS:
            reasons[action]="net_return_or_disagreement"
        elif min(g.values())<=max(d.values()):
            reasons[action]="downside"
        else:
            # Conservative research ranking, not unconditional expected return.
            candidates[action]=min(g.values())-max(d.values())
            reasons[action]="eligible"
    chosen=max(candidates,key=lambda a:(candidates[a],a=="enter")) if candidates else "cash"
    return dict(action=chosen,reasons=reasons,conditional_scores=candidates)


def evaluate(model,rows):
    ordered=sorted(rows,key=lambda r:(r["inputs"]["issued"],r["seq"]))
    if any(a["inputs"]["due"]>b["inputs"]["issued"] for a,b in zip(ordered,ordered[1:])):
        raise ValueError("overlapping evaluation windows")
    totals=dict(enter=0,delay=0,cash=0)
    outcomes=dict(win=0,loss=0,flat=0,unpriced=0)
    reasons={}
    paired_n=0
    sums=dict(chosen=0.,enter=0.,delay=0.,cash=0.)
    for row in ordered:
        choice=choose(model,row)
        action=choice["action"]
        totals[action]+=1
        for a,reason in choice["reasons"].items():
            key=a+":"+reason
            reasons[key]=reasons.get(key,0)+1
        net={a:row["labels"][a]["net_bps"] for a in ("enter","delay")}
        net["cash"]=0.
        chosen=net[action]
        outcomes["unpriced" if chosen is None else "win" if chosen>0 else "loss" if chosen<0 else "flat"]+=1
        if net["enter"] is None or net["delay"] is None:
            continue
        paired_n+=1
        for a in net:
            sums[a]+=net[a]
        sums["chosen"]+=chosen
    return dict(state="retrospective_frozen_model_shadow",model_id=model["model_id"],
                decisions=totals,outcomes=outcomes,reasons=reasons,
                matched_all_actions_n=paired_n,excluded_from_comparison=len(rows)-paired_n,
                matched_mean_bps={k:v/paired_n if paired_n else None for k,v in sums.items()},
                prospective_receipts=False,promotion_eligible=False)
