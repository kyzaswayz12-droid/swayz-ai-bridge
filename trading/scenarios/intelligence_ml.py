"""Fixed regularised ML challengers; no tuning on evaluation data or trading hooks."""
import math
from hashlib import sha256
import numpy as np
from .intelligence_evidence import canonical
from . import intelligence_models as baseline

# Explicit original-decision feature allowlist; no settlement or outcome fields.
FEATURES = ("spread_bps","buy_share","bid_share","normal_bps",
            "peer_premium_bps","own_move_bps","peer_move_bps",
            "external_move","btc_move","trigger","confirmed",
            "london_bps","opening_bps","index_move","cost_gap")
LAMBDA = 1.0
TARGETS = ("execution_probability","profit_probability_given_priced",
           "mean_net_bps_given_priced","mean_downside_bps_given_priced")


def target(label, name):
    net = label["net_bps"]
    if name == TARGETS[0]:
        return label["executable"]
    if net is None:
        return None
    if name == TARGETS[1]:
        return float(net > 0)
    return net if name == TARGETS[2] else max(0., -net)


def value(row, key):
    val = row["inputs"].get("features", {}).get(key)
    return float(val) if type(val) in (int, float, bool) and math.isfinite(val) else None


def design(rows, keys, means, scales):
    data = [[1.] + [(value(row,k)-m)/s if value(row,k) is not None else 0.
                    for k,m,s in zip(keys,means,scales)]
            + [float(value(row,k) is None) for k in keys] for row in rows]
    return np.asarray(data, dtype=float).reshape(len(rows),1+2*len(keys))


def sigmoid(z):
    return 1./(1.+np.exp(-np.clip(z,-35,35)))


def fit_target(rows, action, name):
    eligible = [r for r in rows if target(r["labels"][action],name) is not None]
    policy = baseline.POLICY["training"]
    if len(eligible)<policy["min_nonoverlap"] or len({r["inputs"]["issued"]//86400 for r in eligible})<policy["min_utc_dates"]:
        return None
    keys, means, scales = [], [], []
    for k in FEATURES:
        values = [value(r,k) for r in eligible]
        present = [v for v in values if v is not None]
        # Fixed coverage floor; feature selection uses training inputs only.
        if len(present)<.8*len(eligible):
            continue
        m, s = float(np.mean(present)), float(np.std(present))
        if not math.isfinite(m) or not math.isfinite(s) or s<=1e-12:
            continue
        keys.append(k)
        means.append(m)
        scales.append(s)
    if not keys:
        return None
    x = design(eligible,keys,means,scales)
    y = np.asarray([target(r["labels"][action],name) for r in eligible],dtype=float)
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("nonfinite research data")
    penalty = np.eye(x.shape[1])*LAMBDA
    penalty[0,0]=0.
    logistic = name in TARGETS[:2]
    if logistic:
        if len(set(y))<2:
            return None
        # Fixed damped Newton iteration with backtracking on penalised log loss.
        w=np.zeros(x.shape[1])
        def loss(w):
            z=x@w
            return float(np.sum(np.logaddexp(0,z)-y*z)+.5*w@penalty@w)
        converged=False
        for _ in range(80):
            p=sigmoid(x@w)
            gradient=x.T@(p-y)+penalty@w
            if np.linalg.norm(gradient,np.inf)<1e-6:
                converged=True
                break
            h=x.T@(x*(p*(1-p))[:,None])+penalty
            step=np.linalg.solve(h,gradient)
            old=loss(w)
            for power in range(20):
                candidate=w-step/(2**power)
                if loss(candidate)<old:
                    w=candidate
                    break
            else:
                break
        if not converged:
            return None
    else:
        w=np.linalg.solve(x.T@x+penalty,x.T@y)
    if not np.isfinite(w).all():
        return None
    return dict(kind="logistic" if logistic else "ridge",keys=keys,means=means,
                scales=scales,weights=w.tolist(),n=len(eligible),
                dates=len({r["inputs"]["issued"]//86400 for r in eligible}),
                intercept_baseline=float(np.mean(y)))


def fit(rows, cutoff):
    base=baseline.fit(rows,cutoff)
    if base is None:
        return None
    models={a:{name:fit_target(rows,a,name) for name in TARGETS} for a in baseline.ACTIONS}
    artifact=dict(version="fixed-regularised-v1",scope=base["scope"],cutoff=cutoff,
                  baseline_id=base["model_id"],models=models,penalty=LAMBDA,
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
        for name, fitted in targets.items():
            if fitted is None:
                continue
            # Abstain when no trained feature is present. Both models score same rows.
            eligible=[r for r in rows if target(r["labels"][action],name) is not None
                      and any(value(r,k) is not None for k in fitted["keys"])]
            y=np.asarray([target(r["labels"][action],name) for r in eligible],dtype=float)
            prediction=design(eligible,fitted["keys"],fitted["means"],fitted["scales"])@np.asarray(fitted["weights"])
            base=fitted["intercept_baseline"]
            if fitted["kind"]=="logistic":
                prediction=sigmoid(prediction)
                challenger_loss=(prediction-y)**2
                baseline_loss=(base-y)**2
                metric="brier"
            else:
                if name==TARGETS[3]:
                    prediction=np.maximum(0.,prediction)
                challenger_loss=np.abs(prediction-y)
                baseline_loss=np.abs(base-y)
                metric="mae_bps"
            scores[action][name]=dict(n=len(y),excluded=len(rows)-len(y),metric=metric,
                challenger=float(np.mean(challenger_loss)) if len(y) else None,
                baseline=float(np.mean(baseline_loss)) if len(y) else None)
    return dict(model_id=model["model_id"],scores=scores,test_n=len(rows),
                descriptive_only=True,promotion_eligible=False)
