"""Local shared return/downside model for closed-bar entry scenarios."""

import numpy as np
import pandas as pd
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from trading.btc_swing_hybrid import network_outputs

from .common import SPLIT, summary

CONTEXT = ["move24", "vol24", "relvol", "move3"]
TARGETS = ["net_return_bps", "loss_magnitude_bps"]


def vector(frame, ids):
    identity = [(frame.id == s).astype(float).rename(f"scenario_{s}") for s in ids]
    return pd.concat([frame[CONTEXT], *identity], axis=1)


def fit_and_evaluate(events):
    # Exit overlays and passive controls have a different target from opening a long.
    df = events[
        (events.arm == "signal") & (~events.id.isin([32, 34])) & events.net_bps.notna()
    ].copy()
    fit = df[df.exit < SPLIT].sort_values(["decision", "id"])
    later = df[df.decision >= SPLIT].copy()
    ids = sorted(fit.id.unique().tolist())
    later = later[later.id.isin(ids)]
    if not ids or later.empty:
        raise ValueError("Both fitting and later completed outcomes are required")
    x = vector(fit, ids)
    xscale = StandardScaler().fit(x)
    y = np.column_stack((fit.net_bps, np.maximum(0, -fit.net_bps)))
    yscale = StandardScaler().fit(y)
    network = MLPRegressor(
        hidden_layer_sizes=(16, 8),
        activation="tanh",
        max_iter=150,
        random_state=42,
        alpha=0.05,
        tol=0.0002,
    )
    network.fit(xscale.transform(x), yscale.transform(y))
    features = vector(later, ids)
    pred = yscale.inverse_transform(network.predict(xscale.transform(features)))
    mean_by_id = fit.groupby("id").net_bps.mean()
    later["predicted_net_bps"] = pred[:, 0]
    later["predicted_loss_bps"] = pred[:, 1].clip(0)
    later["realized_loss_bps"] = (-later.net_bps).clip(lower=0)
    later["constant_bps"] = later.id.map(mean_by_id)
    action = later.predicted_net_bps > 0
    win = later.net_bps > 0
    later["judgement"] = np.select(
        [action & win, action & ~win, ~action & win],
        ["took_winner", "took_loss", "missed_winner"],
        "avoided_loss",
    )
    later["better_action_in_hindsight"] = np.where(win, "enter", "cash")
    model = {
        "format_version": 1,
        "scenario_ids": ids,
        "features": list(x.columns),
        "targets": TARGETS,
        "center": xscale.mean_.tolist(),
        "scale": xscale.scale_.tolist(),
        "trees": [],
        "target_centers": yscale.mean_.tolist(),
        "target_scales": yscale.scale_.tolist(),
        "layers": [
            {"weights": w.T.tolist(), "bias": b.tolist()}
            for w, b in zip(network.coefs_, network.intercepts_)
        ],
        "last_training_exit": fit.exit.max().isoformat(),
        "first_later_decision": later.decision.min().isoformat(),
    }
    check = (
        np.asarray(network_outputs(model, features.iloc[0].tolist())) * yscale.scale_
        + yscale.mean_
    )
    if not np.allclose(check, pred[0]):
        raise ValueError("Saved artifact differs from the fitted network")
    metrics = {
        "earlier_examples": len(fit),
        "later_examples": len(later),
        "ids_with_training": ids,
        "net_return_mae_bps": round(
            abs(later.predicted_net_bps - later.net_bps).mean(), 3
        ),
        "scenario_average_mae_bps": round(
            abs(later.constant_bps - later.net_bps).mean(), 3
        ),
        "downside_mae_bps": round(
            abs(later.predicted_loss_bps - later.realized_loss_bps).mean(), 3
        ),
        "decisions": {
            str(k): int(v) for k, v in later.judgement.value_counts().items()
        },
        "take_all": summary(later.net_bps),
        "selected": summary(later.loc[action, "net_bps"]),
        "per_opportunity_with_cash": summary(later.net_bps.where(action, 0)),
        "scope": "Overlapping labeled opportunities; event-level predictions, no portfolio P&L.",
    }
    return model, metrics, later


def hourly_report(events):
    out = {}
    for sid, rows in events.groupby("id"):
        result = {}
        for label, group in (
            ("earlier", rows[rows.exit < SPLIT]),
            ("later", rows[rows.decision >= SPLIT]),
        ):
            result[label] = {}
            for arm in ("signal", "control"):
                sub = group[group.arm == arm]
                result[label][arm] = {
                    "gross": summary(sub.gross_bps),
                    "net": summary(sub.net_bps),
                    "missing": int(sub.net_bps.isna().sum()),
                }
            if sid == 11:
                usable = group.dropna(subset=["net_bps"]).copy()
                usable["local_hour"] = usable.decision.dt.tz_convert(
                    "Europe/London"
                ).dt.hour

                def difference(frame):
                    means = (
                        frame.groupby(["local_hour", "arm"]).net_bps.mean().unstack()
                    )
                    if not {"signal", "control"} <= set(means):
                        return None
                    means = means.dropna()
                    if means.empty:
                        return None
                    weights = (
                        frame[frame.arm == "signal"]
                        .local_hour.value_counts()
                        .reindex(means.index)
                    )
                    return float(
                        np.average(means.signal - means.control, weights=weights)
                    )

                result[label]["hour_matched_difference_bps"] = difference(usable)
        out[str(sid)] = result
    return out
