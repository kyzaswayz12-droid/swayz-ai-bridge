"""Compare BTC downside probability models on chronological development dates."""
import argparse
from collections import Counter
from datetime import datetime
import json
from math import exp
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from .btc_style_research import CANDLE_SLIPPAGE, POLICY, HOUR, read_candles, swing_cases
from .btc_swing_context_data import derivatives_features, macro_features, macro_timeline, read_hourly_liquidity
from .btc_swing_downside import marked_downside
from .btc_swing_hybrid import FEATURES, TREE_INPUTS, example_features, learn_tree, network_outputs, neural_inputs
from .btc_swing_single_position import HOLD, LAG, evaluate, iso, utc_day

DATES = ("2025-04-01", "2025-07-01", "2025-10-01", "2026-01-01",
         "2026-04-01", "2026-07-01", "2026-09-01")
RISK_BPS = 500
SIT_OUT = 0.25
NAMES = {
    "macro": ("cpi_monthly_percent", "log_hours_since_cpi", "log_hours_since_fomc",
              "cpi_last_24h", "fomc_last_24h"),
    "positioning": ("perp_funding_bps", "perp_premium_bps", "log_funding_age_hours"),
    "open_interest": ("perp_open_interest_change_bps",),
    "liquidity": ("coinbase_spread_bps", "kraken_spread_bps", "log_coinbase_top_depth",
                  "log_kraken_top_depth", "venue_gap_bps", "log_coinbase_minute_volume",
                  "log_kraken_minute_volume", "coinbase_volume_available", "kraken_volume_available"),
}


def independent(rows):
    chosen = []
    next_at = 0
    for row in rows:
        if row["at"] >= next_at:
            chosen.append(row)
            next_at = row["at"] + LAG + HOLD
    return chosen


def observations(candles, liquidity, macro, derivatives, oi):
    funding, premium = ({int(k): v for k, v in derivatives[name].items()} for name in ("funding", "premium"))
    funding_times = sorted(funding)
    oi = {int(k): v for k, v in oi.items()}
    for row in swing_cases(candles):
        if row["style"] != "swing_72h" or row["side"] != "long" or row["net_bps"] is None:
            continue
        at = int(datetime.fromisoformat(row["at_utc"]).timestamp())
        price = example_features(candles, at, row["features"])
        if price is None:
            continue
        positioning = derivatives_features(at, funding_times, funding, premium)
        open_interest = oi.get(at - HOUR)
        yield {
            "at": at, "price": price, "macro": macro_features(at, macro), "liquidity": liquidity.get(at),
            "positioning": positioning,
            "open_interest": (open_interest,) if open_interest is not None else None,
            "net": row["net_bps"], "event": marked_downside(candles, at) > RISK_BPS,
        }


def metrics(rows, probs):
    if not rows:
        return None
    event = np.asarray([row["event"] for row in rows], dtype=bool)
    probs = np.asarray(probs)
    blocked = probs >= SIT_OUT
    return {
        "rows": len(rows), "events": int(event.sum()), "predicted_events": int(blocked.sum()),
        "captured_events": int((blocked & event).sum()),
        "non_events_flagged": int((blocked & ~event).sum()),
        "mean_probability": float(probs.mean()), "brier": float(np.mean((probs - event)**2)),
    }


def values(row, groups):
    return [*row["price"], *(value for group in groups for value in row[group])]


def fit_linear(train, rows, groups):
    x = [values(row, groups) for row in train]
    scale = StandardScaler().fit(x)
    model = LogisticRegression(C=0.1, max_iter=300).fit(scale.transform(x), [row["event"] for row in train])
    return model.predict_proba(scale.transform([values(row, groups) for row in rows]))[:, 1]


def linear_experiment(rows, groups):
    cohort = [row for row in rows if all(row[g] is not None for g in groups)]
    output = {}
    for start, end in zip(DATES, DATES[1:]):
        a,b = map(utc_day,(start,end))
        train = [r for r in cohort if r["at"]+LAG+HOLD<a]
        test = [r for r in cohort if a<=r["at"] and r["at"]+LAG+HOLD<b]
        episodes = independent(test)
        fit_episodes = independent(train)
        report = {"fit_rows":len(train), "test_rows":len(test), "fit_episodes":len(fit_episodes),
                  "test_episodes":len(episodes),
                  "test_events":sum(r["event"] for r in test)}
        if not episodes or len(fit_episodes)<5 or len({r["event"] for r in train})<2:
            report["status"] = "insufficient_matched_history"
        else:
            report["status"] = "exploratory"
            for label, sources in (("price", ()), ("price_and_context", groups)):
                report[label] = metrics(episodes,fit_linear(train, episodes, sources))
            report["frequency"] = metrics(episodes,[np.mean([r["event"] for r in train])]*len(episodes))
        output[start]=report
    return output


def fit_network(train, groups, forecast_start):
    boundary=train[len(train)*55//100]["at"]
    earlier=[r for r in train if r["at"]+LAG+HOLD<boundary]
    later=[r for r in train if r["at"]>=boundary]
    if len(earlier)<144 or len({r["event"] for r in later})<2:
        raise ValueError("Expected prior tree history and both later event classes")
    names = [*FEATURES,*(k for g in groups for k in NAMES[g])]
    x=[values(row,groups) for row in later]
    scaler=StandardScaler().fit(x)
    trees=[learn_tree([(r["at"],r["price"],float(r["event"])) for r in earlier], columns)
           for columns in TREE_INPUTS]
    for tree in trees:
        for node in tree["nodes"]:
            node["severe_event_fraction"] = node.pop("mean_net_return_bps")
    model={"format_version":1, "target":"hourly_marked_loss_over_5_percent_within_72_hours",
           "features":names,"center":scaler.mean_.tolist(),"scale":scaler.scale_.tolist(),"trees":trees,
           "threshold":SIT_OUT,"fit":{"tree_rows":len(earlier),"neural_rows":len(later),
           "last_tree_outcome":iso(earlier[-1]["at"]+LAG+HOLD),
           "first_neural_decision":iso(boundary),"last_neural_outcome":iso(later[-1]["at"]+LAG+HOLD),
           "forecast_start":iso(forecast_start)}}
    mlp=MLPClassifier(hidden_layer_sizes=(16,8),activation="tanh",alpha=0.10,max_iter=600,
                      random_state=42)
    mlp.fit([neural_inputs(model,row) for row in x],[row["event"] for row in later])
    model["layers"]=[{"weights":w.T.tolist(),"bias":b.tolist()} for w,b in
                     zip(mlp.coefs_,mlp.intercepts_,strict=True)]
    model["iterations"]=int(mlp.n_iter_)
    return model


def probability(model, row):
    score, = network_outputs(model,row)
    return 1/(1+exp(-max(-40,min(40,score))))


def hybrid_experiment(candles, rows, groups):
    cohort=[r for r in rows if all(r[k] is not None for k in groups)]
    output={}
    for start,end in zip(DATES,DATES[1:]):
        a,b=map(utc_day,(start,end))
        train=[r for r in cohort if r["at"]+LAG+HOLD<a]
        test=[r for r in cohort if a<=r["at"] and r["at"]+LAG+HOLD<b]
        if not test:
            continue
        price_scaler=StandardScaler().fit([r["price"] for r in train])
        returns=Ridge(alpha=25).fit(price_scaler.transform([r["price"] for r in train]),[r["net"] for r in train])
        predicted=returns.predict(price_scaler.transform([r["price"] for r in test]))
        models={"price":fit_network(train,(),a)}
        if groups:
            models["context"]=fit_network(train,groups,a)
        freq=float(np.mean([r["event"] for r in train]))
        risk=[{"at":row["at"],"event":row["event"],"expected":float(p),"frequency":freq,
               **{name:probability(model,values(row,groups if name=="context" else ()))
                  for name,model in models.items()}} for row,p in zip(test,predicted,strict=True)]
        comparison={}
        for key in ("frequency",*models):
            independent_scores=independent(risk)
            buy=[r for r in risk if r["expected"]>0]
            comparison[key]={"all":metrics(risk,[r[key] for r in risk]),
                             "nonoverlapping":metrics(independent_scores,[r[key] for r in independent_scores]),
                             "positive_return":metrics(buy,[r[key] for r in buy])}
        replay={}
        for key in ("return_only","frequency",*models):
            def accepts(row):
                return row["expected"]>0 and (key=="return_only" or row[key]<SIT_OUT)
            cases=[(row["at"],row) for row in risk]
            replay[key]={"base":evaluate(candles,cases,accepts,a,b),
                         "double_cost":evaluate(candles,cases,accepts,a,b,fee_rate=2*POLICY.fee_rate,
                                                slippage=2*CANDLE_SLIPPAGE)}
        output[start]={"end_exclusive":end,"models":models,"scores":comparison,"policies":replay,"forecasts":risk}
    return output


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles",type=Path,action="append",required=True)
    parser.add_argument("--quotes",type=Path,action="append",default=[])
    parser.add_argument("--volume-features",type=Path,action="append",default=[])
    parser.add_argument("--liquidity-cache",type=Path,required=True)
    for field in ("macro","derivatives","oi","output"):
        parser.add_argument("--"+field,type=Path,required=True)
    args=parser.parse_args()
    candles={}
    for file in args.candles:
        batch=read_candles(file)
        if candles.keys() & batch.keys():
            parser.error("Candle files overlap")
        candles.update(batch)
    if args.liquidity_cache.exists():
        liquidity={int(k):v for k,v in json.loads(args.liquidity_cache.read_text()).items()}
    else:
        liquidity=read_hourly_liquidity(args.quotes,args.volume_features)
        args.liquidity_cache.write_text(json.dumps(liquidity))
    macro_rows=json.loads(args.macro.read_text())
    derivatives=json.loads(args.derivatives.read_text())
    oi=json.loads(args.oi.read_text())
    rows=list(observations(candles,liquidity,macro_timeline(macro_rows),derivatives,oi))
    report={"coverage":{"candles":len(candles),"labeled_rows":len(rows),"nonoverlapping_rows":len(independent(rows)),
                        "liquidity_hours":len(liquidity),"macro_events":dict(Counter(r["kind"] for r in macro_rows)),
                        "funding_prints":len(derivatives["funding"]),"premium_hours":len(derivatives["premium"]),
                        "open_interest_hours":len(oi),
                        "usable_by_source":{g:sum(r[g] is not None for r in rows) for g in NAMES}},
            "ablation":{"+".join(g):linear_experiment(rows,g) for g in
                        (("macro",),("positioning",),("liquidity",),("open_interest",),
                         ("positioning","macro","liquidity"))},
            "hybrid":hybrid_experiment(candles,rows,("macro","positioning"))}
    with args.output.open("x",encoding="utf-8") as stream:
        json.dump(report,stream,indent=2,allow_nan=False)
        stream.write("\n")


if __name__=="__main__":
    main()
