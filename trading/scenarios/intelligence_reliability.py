"""Descriptive model reliability on disjoint chronological evaluation periods.

No automatic winner promotion. Review floors are necessary, not sufficient
for promotion. Forecast accuracy does not establish economic profitability.
"""
import math
from . import intelligence_boosting as boosting
from .monthly_screen import POLICY

DAY=86400
WEEK=7*DAY
METHODS=("linear","forest","boosting","ensemble")


def periods(rows):
    ordered=sorted(rows,key=lambda r:(r["inputs"]["issued"],r["seq"]))
    if any(a["inputs"]["due"]>b["inputs"]["issued"] for a,b in zip(ordered,ordered[1:])):
        raise ValueError("overlapping evaluation windows")
    if not ordered:
        return [],[]
    boundary=ordered[0]["inputs"]["issued"]+(
        ordered[-1]["inputs"]["due"]-ordered[0]["inputs"]["issued"])//2
    return ([r for r in ordered if r["inputs"]["due"]<=boundary and r["observed_at"]<=boundary],
            [r for r in ordered if r["inputs"]["issued"]>=boundary])


def maturity(rows,n):
    if not rows:
        return False
    rules=POLICY["review"]
    issued=[r["inputs"]["issued"] for r in rows]
    return (n>=rules["min_nonoverlap"] and
            max(issued)-min(issued)>=rules["min_elapsed_days"]*DAY and
            len({(t+3*DAY)//WEEK for t in issued})>=rules["min_utc_weeks"])


def review(model,rows):
    if not model.get("boosting"):
        return dict(state="no_common_challenger",promotion_eligible=False)
    early,recent=periods(rows)
    fitted=model["boosting"]
    all_scores=boosting.evaluate(fitted,rows)["scores"]
    early_scores=boosting.evaluate(fitted,early)["scores"]
    recent_scores=boosting.evaluate(fitted,recent)["scores"]
    output={}
    for action,targets in all_scores.items():
        output[action]={}
        for name,total in targets.items():
            a=early_scores[action][name]
            b=recent_scores[action][name]
            models={}
            # Reconstruct the matched sample for maturity, not all scope dates.
            linear=fitted["models"][action][name]["linear"]
            matched=[r for r in rows if boosting.ml.target(r["labels"][action],name) is not None
                     and any(boosting.ml.value(r,k) is not None for k in linear["keys"])]
            mature=maturity(matched,total["n"])
            for method in METHODS:
                old,new=a[method],b[method]
                enough=a["n"]>=60 and b["n"]>=60
                delta=(new-b["baseline"])-(old-a["baseline"]) if enough and old is not None and new is not None else None
                models[method]=dict(score=total[method],
                    baseline_advantage=total["baseline"]-total[method] if total[method] is not None else None,
                    early_n=a["n"],recent_n=b["n"],
                    recent_relative_error_change=delta,
                    deteriorating_relative_to_baseline=delta>0 if delta is not None else None)
            output[action][name]=dict(metric=total["metric"],matched_n=total["n"],
                excluded=total["excluded"],review_floor_met=mature,models=models,
                state="descriptive_review" if mature else "insufficient_review_evidence")
    return dict(state="descriptive_only",model_id=model["model_id"],targets=output,
                automatic_selection=False,promotion_eligible=False)
