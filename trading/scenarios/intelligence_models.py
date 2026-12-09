"""Transparent specialist baseline; offline research, no trading authority."""
from hashlib import sha256
from .intelligence_evidence import canonical
from .intelligence_economics import chronological_split
from .monthly_screen import POLICY, POLICY_HASH

ACTIONS = ("enter", "delay")


def stats(rows, action):
    labels = [r["labels"][action] for r in rows]
    known = [x for x in labels if x["executable"] is not None]
    priced = [x["net_bps"] for x in labels if x["net_bps"] is not None]
    return dict(n=len(labels), known_execution=len(known), priced=len(priced),
                execution_probability=sum(x["executable"] for x in known)/len(known) if known else None,
                profit_probability_given_priced=sum(x>0 for x in priced)/len(priced) if priced else None,
                mean_net_bps_given_priced=sum(priced)/len(priced) if priced else None,
                mean_downside_bps_given_priced=sum(max(0,-x) for x in priced)/len(priced) if priced else None)


def fit(rows, cutoff):
    policy = POLICY["training"]
    if any(r["observed_at"] > cutoff or r["inputs"]["due"] > cutoff for r in rows):
        raise ValueError("future training evidence")
    scopes = {r["inputs"]["scope"] for r in rows}
    if len(scopes)>1:
        raise ValueError("mixed scopes")
    ordered = sorted(rows,key=lambda r:(r["inputs"]["issued"],r["seq"]))
    if any(a["inputs"]["due"] > b["inputs"]["issued"] for a,b in zip(ordered,ordered[1:])):
        raise ValueError("overlapping training evidence")
    dates = len({r["inputs"]["issued"]//86400 for r in ordered})
    if len(ordered)<policy["min_nonoverlap"] or dates<policy["min_utc_dates"]:
        return None
    forecasts = {a:stats(ordered,a) for a in ACTIONS}
    paired = [r for r in ordered if all(r["labels"][a]["net_bps"] is not None for a in ACTIONS)]
    paired_dates = len({r["inputs"]["issued"]//86400 for r in paired})
    advantage = None
    if len(paired)>=policy["min_nonoverlap"] and paired_dates>=policy["min_utc_dates"]:
        advantage = sum(r["labels"]["delay"]["net_bps"]-r["labels"]["enter"]["net_bps"] for r in paired)/len(paired)
    # Each specialist must independently meet the existing maturity floor.
    for a in ACTIONS:
        for fields, predicate in (
            (("execution_probability",),lambda x:x["executable"] is not None),
            (("profit_probability_given_priced","mean_net_bps_given_priced","mean_downside_bps_given_priced"),
             lambda x:x["net_bps"] is not None)):
            subset=[r for r in ordered if predicate(r["labels"][a])]
            if len(subset)<policy["min_nonoverlap"] or len({r["inputs"]["issued"]//86400 for r in subset})<policy["min_utc_dates"]:
                for field in fields:
                    forecasts[a][field]=None
    model=dict(version="scope-baseline-v1",policy_hash=POLICY_HASH,cutoff=cutoff,
               scope=next(iter(scopes)),n=len(ordered),dates=dates,
               evidence_digest=sha256(canonical(ordered).encode()).hexdigest(),
               forecasts=forecasts,paired_n=len(paired),paired_dates=paired_dates,
               delay_minus_enter_bps_given_paired=advantage,
               fee_provenance="configured_paper_rates_only",promotion_eligible=False)
    model["model_id"]=sha256(canonical(model).encode()).hexdigest()
    return model


def evaluate(model, rows):
    """Score fixed forecasts; missing outcomes are excluded with counts."""
    if any(r["inputs"]["issued"]<=model["cutoff"] or r["captured_at"]<=model["cutoff"]
           or r["inputs"]["scope"]!=model["scope"] for r in rows):
        raise ValueError("invalid test evidence")
    result={}
    for a in ACTIONS:
        f=model["forecasts"][a]
        scores={}
        for key,target,loss in (
            ("execution_probability",lambda x:x["executable"],lambda p,y:(p-y)**2),
            ("profit_probability_given_priced",lambda x:None if x["net_bps"] is None else x["net_bps"]>0,lambda p,y:(p-y)**2),
            ("mean_net_bps_given_priced",lambda x:x["net_bps"],lambda p,y:abs(p-y)),
            ("mean_downside_bps_given_priced",lambda x:None if x["net_bps"] is None else max(0,-x["net_bps"]),lambda p,y:abs(p-y))):
            ys=[target(r["labels"][a]) for r in rows]
            ys=[y for y in ys if y is not None]
            p=f[key]
            scores[key]=dict(n=len(ys),excluded=len(rows)-len(ys),
                             score=sum(loss(p,y) for y in ys)/len(ys) if p is not None and ys else None)
        result[a]=scores
    return dict(model_id=model["model_id"],test_n=len(rows),scores=result,
                descriptive_only=True,promotion_eligible=False)


def study(db, cutoff, as_of, embargo_seconds=0):
    result={}
    for scope, split in chronological_split(db,cutoff,as_of,embargo_seconds).items():
        model=fit(split["train"],cutoff)
        result[scope]=dict(train_n=len(split["train"]),test_n=len(split["test"]),
                           model=model,evaluation=evaluate(model,split["test"]) if model else None)
    return result
