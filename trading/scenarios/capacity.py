"""Learn how often an eligible probe has sufficient evidence to price its outcome."""

import json

import numpy as np
import pandas as pd
from sklearn.tree import DecisionTreeRegressor, export_text

from .common import CUTOFF


def fit_capacity(path, fit_days):
    frame = pd.DataFrame(json.loads(path.read_text())["daily_groups"])
    frame["date"] = pd.to_datetime(frame.day, utc=True)
    if (
        (frame.date >= CUTOFF).any()
        or (frame.priced > frame.eligible).any()
        or (frame.priced < 0).any()
    ):
        raise ValueError("Invalid date or probe counts")
    frame = frame[frame.eligible > 0].copy()
    dates = sorted(frame.date.unique())
    if fit_days < 2 or fit_days >= len(dates):
        raise ValueError("Need at least two fitting days and a later day")
    ids = frame.date < dates[fit_days]
    frame["observed_fraction"] = frame.priced / frame.eligible
    frame["log_size"] = np.log(frame.size_units)
    frame["scenario"] = frame.id.astype(str)
    traits = ["scenario", "venue", "arm"]
    train, test = frame[ids], frame[~ids].copy()

    # Fix categorical vocabulary on fitting days only.
    def features(rows):
        return pd.get_dummies(rows[traits + ["log_size"]], columns=traits, dtype=float)

    x = features(train)
    decision_tree = DecisionTreeRegressor(
        max_depth=5, min_samples_leaf=8, random_state=0
    )
    decision_tree.fit(x, train.observed_fraction, sample_weight=train.eligible)
    test["tree_fraction"] = decision_tree.predict(
        features(test).reindex(columns=x.columns, fill_value=0)
    )
    keys = ["id", "venue", "arm", "size_units"]
    means = train.groupby(keys)[["priced", "eligible"]].sum()
    prior = train.priced.sum() / train.eligible.sum()
    test["historical_group_fraction"] = (
        (means.priced / means.eligible)
        .reindex(pd.MultiIndex.from_frame(test[keys]))
        .fillna(prior)
        .to_numpy()
    )
    out = {
        "fitting_days": [d.date().isoformat() for d in dates[:fit_days]],
        "later_days": [d.date().isoformat() for d in dates[fit_days:]],
        "fitting_groups": len(train),
        "later_groups": len(test),
        "distinct_trained_scenarios": sorted(map(int, train.id.unique())),
        "target": "Fraction of eligible probes on a sampled day that can be priced given data freshness and displayed size. This is a data-coverage target.",
        "weighted_mean_absolute_error_percentage_points": {
            label: round(
                100
                * np.average(
                    abs(test[col] - test.observed_fraction), weights=test.eligible
                ),
                4,
            )
            for label, col in (
                ("decision_tree", "tree_fraction"),
                ("historical_group", "historical_group_fraction"),
            )
        },
        "features": list(x.columns),
        "tree_rules": export_text(
            decision_tree, feature_names=list(x.columns), decimals=5
        ),
    }
    return out, test
