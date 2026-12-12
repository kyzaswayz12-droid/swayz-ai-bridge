"""Synthetic-only model benchmark. No real learner data accepted by this API.

The fixture is generated internally, not supplied by a caller or read from a
dataset record. Real data admission requires a separate reviewed implementation.
"""
import numpy as np
import sklearn
from sklearn.linear_model import Ridge, LogisticRegression
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits
from .knowledge import canonical, digest, COMMIT

SEED=42
FAMILIES=("ridge","logistic","random_forest","gradient_boosting","mlp")
FEATURES=["synthetic_momentum","synthetic_liquidity","synthetic_volatility"]

def fixture():
    rng=np.random.default_rng(SEED)
    x=rng.normal(size=(600,3))
    # Artificial signal and costs, no historical market observations.
    comparator=np.zeros(600)
    policy=12*x[:,0]+5*x[:,1]-4*x[:,2]**2-3+rng.normal(0,8,600)
    return x,policy,comparator

def tree_artifact(tree):
    t=tree.tree_
    return {"left":t.children_left.tolist(),"right":t.children_right.tolist(),
            "feature":t.feature.tolist(),"threshold":t.threshold.tolist(),
            "value":t.value[:,0,0].tolist()}

def portable(name,model,scaler,center,spread):
    a={"family":name,"feature_names":FEATURES,"center":scaler.mean_.tolist(),
       "scale":scaler.scale_.tolist(),"output":"probability" if name=="logistic" else "net_advantage_bps"}
    if name in ("ridge","logistic"):
        a.update(weights=np.asarray(model.coef_).reshape(-1).tolist(),
                 bias=float(np.asarray(model.intercept_).reshape(-1)[0]))
    elif name=="random_forest":
        a["trees"]=[tree_artifact(t) for t in model.estimators_]
    elif name=="gradient_boosting":
        a.update(trees=[tree_artifact(t[0]) for t in model.estimators_],
                 initial=float(model.init_.constant_.reshape(-1)[0]),learning_rate=model.learning_rate)
    else:
        a.update(layers=[{"weights":w.tolist(),"bias":v.tolist()}
                         for w,v in zip(model.coefs_,model.intercepts_)],
                 target_center=center,target_scale=spread)
    return a

def predict_artifact(a,raw):
    x=(np.asarray(raw,dtype=float)-a["center"])/a["scale"]
    family=a["family"]
    if family in ("ridge","logistic"):
        z=x@a["weights"]+a["bias"]
        return 1/(1+np.exp(-np.clip(z,-700,700))) if family=="logistic" else z
    if family in ("random_forest","gradient_boosting"):
        def one(t,row):
            node=0
            while t["left"][node]!=-1:
                node=t["left"][node] if row[t["feature"][node]]<=t["threshold"][node] else t["right"][node]
            return t["value"][node]
        values=np.asarray([[one(t,row) for row in x] for t in a["trees"]])
        return values.mean(axis=0) if family=="random_forest" else a["initial"]+a["learning_rate"]*values.sum(axis=0)
    if family=="mlp":
        for i,layer in enumerate(a["layers"]):
            x=x@layer["weights"]+layer["bias"]
            if i<len(a["layers"])-1:
                x=np.tanh(x)
        return x.reshape(-1)*a["target_scale"]+a["target_center"]
    raise ValueError("Unknown model family")

def metrics(pred,p,c,probability=False):
    edge=p-c
    choose=pred> (0.5 if probability else 0)
    result={"rows":len(p),"selected":int(choose.sum()),
            "mean_net_bps":float(np.where(choose,p,c).mean()),
            "always_policy_bps":float(p.mean()),"always_comparator_bps":float(c.mean()),
            "choice_accuracy":float((choose==(edge>0)).mean()),
            "mean_regret_bps":float((np.maximum(p,c)-np.where(choose,p,c)).mean())}
    if probability:
        result["brier_score"]=float(np.mean((pred-(edge>0))**2))
    else:
        result["advantage_mae_bps"]=float(np.mean(abs(pred-edge)))
    return result

def run_synthetic(bank,*,source_commit,created_at):
    if not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit) or type(created_at) is not int or created_at<=0:
        raise ValueError("Explicit benchmark provenance required")
    x,p,c=fixture()
    # Fixed chronological fixture splits, with 10 unused rows between splits.
    splits={"train":slice(0,350),"validation":slice(360,470),"test":slice(480,600)}
    tr=splits["train"]
    y=p-c
    scaler=StandardScaler().fit(x[tr])
    xx=scaler.transform(x)
    center=float(y[tr].mean())
    spread=float(y[tr].std())
    models={
        "ridge":Ridge(alpha=1.0),
        "logistic":LogisticRegression(random_state=SEED,max_iter=300),
        "random_forest":RandomForestRegressor(n_estimators=32,max_depth=5,min_samples_leaf=8,random_state=SEED,n_jobs=1),
        "gradient_boosting":GradientBoostingRegressor(n_estimators=40,max_depth=2,random_state=SEED),
        "mlp":MLPRegressor(hidden_layer_sizes=(16,8),activation="tanh",solver="lbfgs",alpha=1,max_iter=600,random_state=SEED)}
    results={}
    artifacts={}
    with threadpool_limits(limits=1):
        for name,model in models.items():
            target=(y[tr]>0).astype(int) if name=="logistic" else (y[tr]-center)/spread if name=="mlp" else y[tr]
            model.fit(xx[tr],target)
            a=portable(name,model,scaler,center,spread)
            artifacts[name]=a
            results[name]={}
            for part in ("validation","test"):
                sl=splits[part]
                predicted=model.predict_proba(xx[sl])[:,1] if name=="logistic" else model.predict(xx[sl])
                if name=="mlp":
                    predicted=predicted*spread+center
                restored=predict_artifact(a,x[sl])
                if not np.allclose(predicted,restored,rtol=1e-6,atol=1e-6):
                    raise ValueError("Portable model inference mismatch")
                results[name][part]=metrics(restored,p[sl],c[sl],name=="logistic")
    # Rank only on validation. Test results are descriptive synthetic checks.
    selected=max(FAMILIES,key=lambda name:results[name]["validation"]["mean_net_bps"])
    common={"synthetic_only":True,"market_evidence":False,"execution_authorised":False,
            "promotion_eligible":False}
    bank.db.execute("BEGIN IMMEDIATE")
    try:
        def register(kind,parents,payload,meta):
            sha=bank.put(canonical(payload))
            return bank.register(kind=kind,source_commit=source_commit,created_at=created_at,
                parents=parents,artifacts=[sha],metadata={**common,**meta})
        evidence=register("market_evidence",[],{"x":x.tolist(),"policy":p.tolist(),"comparator":c.tolist()},
                          {"source":"generated_fixture","seed":SEED})
        dataset=register("dataset",[evidence],{"splits":{k:[v.start,v.stop] for k,v in splits.items()},"features":FEATURES},
                         {"training_approved":False,"synthetic_benchmark_only":True,"sealed_test":False})
        experiment=register("experiment",[dataset],{"families":list(FAMILIES),"seed":SEED,"sklearn":sklearn.__version__,
            "numpy":np.__version__,"selection":"validation_mean_net_bps","parameters":{n:m.get_params() for n,m in models.items()}},{})
        ids={}
        for name in FAMILIES:
            model=register("model",[experiment],artifacts[name],{"family":name})
            ids[name]=register("evaluation",[model,dataset],results[name],{"family":name,"selected_on_validation":name==selected})
        bank.db.execute("COMMIT")
    except BaseException:
        bank.db.execute("ROLLBACK")
        raise
    return {**common,"dataset":dataset,"experiment":experiment,"evaluations":ids,
            "selected_on_validation":selected,"metrics":results}
