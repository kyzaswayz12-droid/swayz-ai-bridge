"""Bounded randomized regression-tree ensemble, research only.

Fixed seed, depth and leaf sizes; no test-driven tuning or new dependencies.
Probability targets use leaf frequencies, not classification decisions.
"""
from hashlib import sha256
import numpy as np
from .intelligence_evidence import canonical
from . import intelligence_ml as ml
from . import intelligence_models as baseline

TREES=16
DEPTH=3
LEAF=20
SEED=118


def tree(x,y,rng,depth=0):
    mean=float(np.mean(y))
    node={"mean":mean}
    if depth>=DEPTH or len(y)<2*LEAF or np.var(y)<=1e-12:
        return node
    best=None
    parent=float(np.sum((y-mean)**2))
    columns=rng.choice(x.shape[1],size=max(1,int(np.sqrt(x.shape[1]))),replace=False)
    for col in sorted(columns):
        for threshold in np.unique(np.quantile(x[:,col],[.2,.4,.6,.8])):
            left=x[:,col]<=threshold
            if min(int(left.sum()),int((~left).sum()))<LEAF:
                continue
            a,b=y[left],y[~left]
            loss=float(np.sum((a-a.mean())**2)+np.sum((b-b.mean())**2))
            if loss<parent-1e-12 and (best is None or loss<best[0]):
                best=(loss,int(col),float(threshold),left)
    if best is None:
        return node
    _,col,threshold,left=best
    node.update(column=col,threshold=threshold,
                left=tree(x[left],y[left],rng,depth+1),
                right=tree(x[~left],y[~left],rng,depth+1))
    return node


def predict_tree(node,row):
    while "column" in node:
        node=node["left"] if row[node["column"]]<=node["threshold"] else node["right"]
    return node["mean"]


def fit(rows,cutoff,linear):
    base=baseline.fit(rows,cutoff)
    if base is None or linear is None:
        return None
    if linear["baseline_id"]!=base["model_id"]:
        raise ValueError("mismatched training evidence")
    models={}
    for action,targets in linear["models"].items():
        models[action]={}
        for name,fitted in targets.items():
            if fitted is None:
                continue
            eligible=[r for r in rows if ml.target(r["labels"][action],name) is not None]
            x=ml.design(eligible,fitted["keys"],fitted["means"],fitted["scales"])[:,1:]
            y=np.asarray([ml.target(r["labels"][action],name) for r in eligible],dtype=float)
            rng=np.random.default_rng(SEED)
            # Resample UTC dates as blocks rather than individual correlated rows.
            days=np.asarray([r["inputs"]["issued"]//86400 for r in eligible])
            unique=np.unique(days)
            forest=[]
            for _ in range(TREES):
                drawn=rng.choice(unique,size=len(unique),replace=True)
                indices=np.concatenate([np.flatnonzero(days==d) for d in drawn])
                forest.append(tree(x[indices],y[indices],rng))
            models[action][name]=dict(linear=fitted,trees=forest)
    artifact=dict(version="bounded-block-forest-v1",scope=base["scope"],cutoff=cutoff,
                  baseline_id=base["model_id"],models=models,
                  settings=dict(trees=TREES,max_depth=DEPTH,min_leaf_rows=LEAF,seed=SEED),
                  promotion_eligible=False)
    artifact["model_id"]=sha256(canonical(artifact).encode()).hexdigest()
    return artifact


def evaluate(model,rows):
    if any(r["inputs"]["issued"]<=model["cutoff"] or r["captured_at"]<=model["cutoff"]
           or r["inputs"]["scope"]!=model["scope"] for r in rows):
        raise ValueError("invalid test evidence")
    scores={}
    for action,targets in model["models"].items():
        scores[action]={}
        for name,fitted in targets.items():
            linear=fitted["linear"]
            eligible=[r for r in rows if ml.target(r["labels"][action],name) is not None
                      and any(ml.value(r,k) is not None for k in linear["keys"])]
            x=ml.design(eligible,linear["keys"],linear["means"],linear["scales"])
            y=np.asarray([ml.target(r["labels"][action],name) for r in eligible])
            a=x@np.asarray(linear["weights"])
            b=np.asarray([np.mean([predict_tree(t,row[1:]) for t in fitted["trees"]]) for row in x])
            if linear["kind"]=="logistic":
                a=ml.sigmoid(a)
                loss=lambda p:(p-y)**2
                metric="brier"
            else:
                if name==ml.TARGETS[3]:
                    a=np.maximum(0.,a)
                loss=lambda p:np.abs(p-y)
                metric="mae_bps"
            predictions={"baseline":linear["intercept_baseline"],"linear":a,"forest":b,
                         "equal_weight_ensemble":(a+b)/2}
            scores[action][name]=dict(n=len(y),excluded=len(rows)-len(y),metric=metric,
                **{k:float(np.mean(loss(p))) if len(y) else None for k,p in predictions.items()})
    return dict(model_id=model["model_id"],test_n=len(rows),scores=scores,
                descriptive_only=True,promotion_eligible=False)
