"""Learn paired policy advantage and downside from timestamped research evidence."""

import json
from math import isfinite, log
import numpy as np
import pandas as pd
from sklearn.feature_extraction import DictVectorizer
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from .common import CUTOFF
from .evidence import CONDITIONS, evaluate, net, stamp
from trading.btc_swing_hybrid import network_outputs


def learn_paired(path, cutoff):
    split = pd.Timestamp(cutoff)
    if split.tzinfo is None or split >= CUTOFF:
        raise ValueError("Give a development split with an explicit time zone")
    with path.open() as f:
        raw = [json.loads(line) for line in f if line.strip()]
    evaluate(
        raw
    )  # validates timestamps, coverage, paired accounting and duplicate events
    samples = []
    for r in raw:
        if r["coverage"] != "complete" or not all(
            r["facts"][k] for k in CONDITIONS.get(r["id"], ("registered_trigger",))
        ):
            continue
        attributes = {
            key: str(r[key])
            for key in ("id", "instrument", "venue", "unit", "currency", "spec_version")
        }
        attributes["log_quantity"] = log(r["quantity"])
        for key, value in r.get("known_features", {}).items():
            if type(value) not in (int, float) or not isfinite(value):
                raise ValueError("Signal-time features must be finite numbers")
            attributes["feature_" + key] = float(value)
        a, b = net(r["policy"]), net(r["comparator"])
        samples.append((r, attributes, [a - b, max(-a, 0.0)]))
    fit = [s for s in samples if stamp(s[0], "exit_at") < split]
    later = [s for s in samples if stamp(s[0], "decision_at") >= split]
    if len(fit) < 2 or not later:
        raise ValueError("Insufficient resolved pre-split or later evidence")
    encoder = DictVectorizer(sparse=False)
    x = encoder.fit_transform([s[1] for s in fit])
    xs = StandardScaler().fit(x)
    ys = StandardScaler().fit([s[2] for s in fit])
    network = MLPRegressor(
        hidden_layer_sizes=(12,),
        activation="tanh",
        solver="lbfgs",
        alpha=1.0,
        max_iter=350,
        random_state=13,
    )
    network.fit(xs.transform(x), ys.transform([s[2] for s in fit]))
    seen = {
        (
            r["id"],
            r["instrument"],
            r["venue"],
            r["unit"],
            r["currency"],
            r["spec_version"],
        )
        for r, _, _ in fit
    }
    supported = [
        s
        for s in later
        if tuple(
            s[0][k]
            for k in ("id", "instrument", "venue", "unit", "currency", "spec_version")
        )
        in seen
    ]
    if not supported:
        raise ValueError("No later instrument/scenario also in fitting data")
    xx = encoder.transform([s[1] for s in supported])
    pred = ys.inverse_transform(network.predict(xs.transform(xx)))
    pred[:, 1] = pred[:, 1].clip(0)
    truth = np.asarray([s[2] for s in supported])
    model = dict(
        features=encoder.get_feature_names_out().tolist(),
        targets=["net_advantage_bps", "loss_magnitude_bps"],
        trees=[],
        center=xs.mean_.tolist(),
        scale=xs.scale_.tolist(),
        target_centers=ys.mean_.tolist(),
        target_scales=ys.scale_.tolist(),
        layers=[
            {"weights": w.T.tolist(), "bias": b.tolist()}
            for w, b in zip(network.coefs_, network.intercepts_)
        ],
    )
    portable = np.asarray(network_outputs(model, xx[0])) * ys.scale_ + ys.mean_
    portable[1] = max(0, portable[1])
    if not np.allclose(portable, pred[0]):
        raise ValueError("Portable inference differs")
    metrics = dict(
        split=split.isoformat(),
        fit=len(fit),
        later_scored=len(supported),
        later_unsupported=len(later) - len(supported),
        boundary_purged=len(samples) - len(fit) - len(later),
        network_mae_bps=np.abs(pred - truth).mean(axis=0).tolist(),
        historical_constant_mae_bps=np.abs(ys.mean_ - truth).mean(axis=0).tolist(),
    )
    journal = [
        dict(
            event_id=s[0]["event_id"],
            id=s[0]["id"],
            quantity=s[0]["quantity"],
            unit=s[0]["unit"],
            venue=s[0]["venue"],
            decision_at=s[0]["decision_at"],
            predicted_net_advantage_bps=p[0],
            predicted_downside_bps=p[1],
            realized_net_advantage_bps=y[0],
            realized_downside_bps=y[1],
            hindsight_choice="policy" if y[0] > 0 else "comparator",
        )
        for s, p, y in zip(supported, pred, truth)
    ]
    return model, metrics, journal
