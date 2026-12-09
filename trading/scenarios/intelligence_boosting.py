"""Bounded squared-error gradient boosting, including Brier probability targets."""
from hashlib import sha256
import numpy as np
from .intelligence_evidence import canonical
from . import intelligence_ml as ml
from . import intelligence_forest as forest

STEPS=12
RATE=.15


def fit(rows, cutoff, fitted_forest):
    if fitted_forest is None:
        return None
    base=ml.baseline.fit(rows,cutoff)
    if base is None or fitted_forest["baseline_id"]!=base["model_id"]:
        raise ValueError("mismatched training evidence")
    models={}
    for action, targets in fitted_forest["models"].items():
        models[action]={}
        for name, fitted in targets.items():
            linear=fitted["linear"]
            eligible=[r for r in rows if ml.target(r["labels"][action],name) is not None]
            x=ml.design(eligible,linear["keys"],linear["means"],linear["scales"])[:,1:]
            y=np.asarray([ml.target(r["labels"][action],name) for r in eligible],dtype=float)
            start=float(y.mean())
            prediction=np.full(len(y),start)
            rng=np.random.default_rng(forest.SEED)
            trees=[]
            for _ in range(STEPS):
                node=forest.tree(x,y-prediction,rng)
                prediction+=RATE*np.asarray([forest.predict_tree(node,row) for row in x])
                trees.append(node)
            models[action][name]=dict(linear=linear,forest=fitted["trees"],start=start,trees=trees)
    artifact=dict(version="bounded-squared-boost-v1",scope=base["scope"],cutoff=cutoff,
                  baseline_id=base["model_id"],models=models,steps=STEPS,rate=RATE,
                  promotion_eligible=False)
    artifact["model_id"]=sha256(canonical(artifact).encode()).hexdigest()
    return artifact


def evaluate(model, rows):
    if any(r["inputs"]["issued"]<=model["cutoff"] or r["captured_at"]<=model["cutoff"]
           or r["inputs"]["scope"]!=model["scope"] for r in rows):
        raise ValueError("invalid test evidence")
    scores={}
    for action, targets in model["models"].items():
        scores[action]={}
        for name,fitted in targets.items():
            linear=fitted["linear"]
            eligible=[r for r in rows if ml.target(r["labels"][action],name) is not None
                      and any(ml.value(r,k) is not None for k in linear["keys"])]
            x=ml.design(eligible,linear["keys"],linear["means"],linear["scales"])
            y=np.asarray([ml.target(r["labels"][action],name) for r in eligible])
            a=x@np.asarray(linear["weights"])
            b=np.asarray([np.mean([forest.predict_tree(t,row[1:]) for t in fitted["forest"]]) for row in x])
            c=np.asarray([fitted["start"]+model["rate"]*sum(forest.predict_tree(t,row[1:]) for t in fitted["trees"]) for row in x])
            if linear["kind"]=="logistic":
                a=ml.sigmoid(a)
                c=np.clip(c,0,1)
                metric="brier"
                loss=lambda p:(p-y)**2
            else:
                if name==ml.TARGETS[3]:
                    a=np.maximum(0,a)
                    c=np.maximum(0,c)
                metric="mae_bps"
                loss=lambda p:np.abs(p-y)
            predictions=dict(baseline=linear["intercept_baseline"],linear=a,forest=b,
                             boosting=c,ensemble=(a+b+c)/3)
            scores[action][name]=dict(n=len(y),excluded=len(rows)-len(y),metric=metric,
                 **{k:float(np.mean(loss(p))) if len(y) else None for k,p in predictions.items()})
    return dict(model_id=model["model_id"],test_n=len(rows),scores=scores,
                descriptive_only=True,promotion_eligible=False)
