"""Matched position-size research. No capital allocation or execution authority."""
import math
from collections import defaultdict
from .intelligence_economics import rows
from .intelligence_evidence import canonical


def identity(row):
    p=row["inputs"]
    plan=dict(p["plan"])
    quantity=plan.pop("quantity",None)
    venue=plan.get("venue") or (plan.get("policy") if plan.get("actions",{}).get("policy")=="enter" else plan.get("comparator"))
    if type(quantity) not in (int,float) or not math.isfinite(quantity) or quantity<=0 or venue not in ("coinbase","kraken"):
        return None
    # Strictly match everything except registered quantity and scope.
    key=canonical([p["sid"],p["event"],p["issued"],p["entry"],p["due"],
                   venue,row["fee_bps"],plan,p["features"]])
    return key,quantity,venue


def study(db,as_of):
    groups=defaultdict(list)
    excluded=0
    for row in rows(db,as_of):
        key=identity(row)
        if key is None:
            excluded+=1
            continue
        groups[key[0]].append((key[1],key[2],row))
    result={}
    ambiguous=0
    for group in groups.values():
        if len({x[0] for x in group})!=len(group):
            ambiguous+=1
            continue
        group.sort(key=lambda x:x[0])
        for small,large in zip(group,group[1:]):
            s,v,a=small
            l,_,b=large
            for action in ("enter","delay"):
                label=canonical([a["inputs"]["sid"],v,a["inputs"]["due"]-a["inputs"]["entry"],a["fee_bps"],s,l,action])
                cell=result.setdefault(label,dict(matched=0,both_priced=0,
                    small_only_priced=0,large_only_priced=0,neither_priced=0,
                    small_depth_failure=0,large_depth_failure=0,
                    net_difference_sum=0.,size_cost_difference_sum=0.,attributed_pairs=0))
                x,y=a["labels"][action],b["labels"][action]
                cell["matched"]+=1
                cell["small_depth_failure"]+=int(x["executable"] is False)
                cell["large_depth_failure"]+=int(y["executable"] is False)
                u,w=x["net_bps"],y["net_bps"]
                if u is not None and w is not None:
                    cell["both_priced"]+=1
                    cell["net_difference_sum"]+=w-u
                    if x["costs"] is not None and y["costs"] is not None:
                        cell["attributed_pairs"]+=1
                        cell["size_cost_difference_sum"]+=y["costs"]["size_cost"]-x["costs"]["size_cost"]
                elif u is not None:
                    cell["small_only_priced"]+=1
                elif w is not None:
                    cell["large_only_priced"]+=1
                else:
                    cell["neither_priced"]+=1
    for cell in result.values():
        cell["mean_large_minus_small_net_bps"]=cell["net_difference_sum"]/cell["both_priced"] if cell["both_priced"] else None
        cell["mean_additional_size_cost_bps"]=cell["size_cost_difference_sum"]/cell["attributed_pairs"] if cell["attributed_pairs"] else None
    return dict(groups=result,excluded_inputs=excluded,ambiguous_groups=ambiguous,
                overlapping_windows_possible=True,descriptive_only=True,
                promotion_eligible=False,capital_allocation=False)
