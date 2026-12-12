"""Prepare quarantined research dataset previews, never authorise model fitting.

Input is one explicitly selected learner snapshot, not a mixture of sources.
Scope is fixed; overlapping observations are selected without looking at returns.
Frozen evidence remains frozen even after transformation.
"""
import json
from collections import Counter
from .knowledge import canonical,digest,MAX_BYTES,COMMIT,SHA
from .import_learner import finite,AFTER_HOLDOUT

MAX_RECORDS=512
MAX_ROWS=200000

def build_dataset(bank,records,*,scope,train_end,validation_end,test_end,
                  embargo_seconds,source_commit,created_at):
    if (not isinstance(records,list) or not 1<=len(records)<=MAX_RECORDS
            or not all(isinstance(k,str) and SHA.fullmatch(k) for k in records)
            or len(set(records))!=len(records) or not isinstance(scope,list) or not scope
            or not isinstance(scope[-1],list) or not scope[-1]
            or not all(isinstance(k,str) for k in scope[-1])
            or scope[-1]!=sorted(set(scope[-1]))
            or any(type(v) is not int for v in (train_end,validation_end,test_end,embargo_seconds,created_at))
            or not AFTER_HOLDOUT<train_end<validation_end<test_end<=created_at
            or not 0<=embargo_seconds<min(validation_end-train_end,test_end-validation_end)
            or not isinstance(source_commit,str) or not COMMIT.fullmatch(source_commit)):
        raise ValueError("Explicit bounded chronological dataset specification required")
    seen={}
    counts=Counter()
    source=None
    for key in sorted(records):
        doc=bank.get(key)
        meta=doc["metadata"]
        if (doc["kind"]!="market_evidence" or meta.get("source")!="learner_paper_ledger"
                or meta.get("frozen_experiment") is not True or meta.get("training_approved") is not False
                or doc["created_at"]>created_at or len(doc["artifacts"])!=1):
            raise ValueError("Expected quarantined learner evidence")
        identity=(meta["snapshot_sha256"],doc["source_commit"],meta["cutoff"])
        if source is None:
            source=identity
        if identity!=source:
            raise ValueError("Mixed snapshot or cutoff")
        payload=json.loads(bank.read(doc["artifacts"][0]))
        if payload["version"]!=1 or payload["source"]!="learner_paper_ledger" or len(payload["rows"])!=meta["rows"]:
            raise ValueError("Invalid batch manifest")
        for row in payload["rows"]:
            seq=row["seq"]
            fingerprint=digest(canonical(row))
            if seq in seen:
                if seen[seq][0]!=fingerprint:
                    raise ValueError("Conflicting evidence for same sequence")
                counts["duplicates"]+=1
                continue
            if len(seen)>=MAX_ROWS:
                raise ValueError("Dataset row limit exceeded")
            seen[seq]=(fingerprint,row,key)
    parts={"train":[],"validation":[],"test":[]}
    last_end=-1
    events=set()
    for _,row,key in sorted(seen.values(),key=lambda item:(item[1]["issued"],item[1]["seq"])):
        if row["scope"]!=scope:
            counts["other_scope"]+=1
            continue
        if row["event"] in events:
            raise ValueError("Duplicate scope event")
        events.add(row["event"])
        if (any(type(row[k]) is not int for k in ("issued","entry","due","learned_at"))
                or not AFTER_HOLDOUT<=row["issued"]<row["entry"]<row["due"]<=row["learned_at"]<=source[2]
                or sorted(row["features"])!=scope[-1] or not all(finite(v) for v in row["features"].values())
                or any(k in row["plan"] and (type(row["plan"][k]) is not int or row["plan"][k]>row["issued"])
                       for k in ("known_at","regime_known"))):
            raise ValueError("Invalid decision evidence")
        if row["status"]!="complete" or row["training_label_available"] is not True:
            counts["incomplete"]+=1
            continue
        if not all(finite(row[k]) for k in ("policy","control")):
            raise ValueError("Invalid net returns")
        issued,known=row["issued"],row["learned_at"]
        if issued<train_end and known<train_end:
            split="train"
        elif issued>=train_end+embargo_seconds and issued<validation_end and known<validation_end:
            split="validation"
        elif issued>=validation_end+embargo_seconds and issued<test_end and known<test_end:
            split="test"
        else:
            counts["purged_boundary_or_late"]+=1
            continue
        if issued<last_end:
            counts["overlapping"]+=1
            continue
        last_end=row["due"]
        p,c=row["policy"],row["control"]
        advantage=p-c
        if not finite(advantage):
            raise ValueError("Nonfinite target")
        parts[split].append({"seq":row["seq"],"event":row["event"],"issued":issued,
            "entry":row["entry"],"due":row["due"],"learned_at":known,"evidence_record":key,
            "x":[row["features"][k] for k in scope[-1]],
            "y":{"policy_net_bps":p,"comparator_net_bps":c,"net_advantage_bps":advantage,
                 "policy_loss_bps":max(0,-p),"policy_beats_comparator":int(p>c)}})
    # This is not a sealed test set: all three partitions are visible and frozen.
    # Future training must use separately approved non-frozen evidence.
    manifest={"version":1,"source_snapshot":source[0],"source_revision":source[1],
        "source_cutoff":source[2],"scope":scope,"feature_names":scope[-1],
        "train_end":train_end,"validation_end":validation_end,"test_end":test_end,
        "embargo_seconds":embargo_seconds,"excluded":dict(counts),
        "counts":{k:len(v) for k,v in parts.items()},"frozen_experiment":True,
        "training_approved":False,"sealed_test":False,"execution_authorised":False}
    payload=canonical({"manifest":manifest,"partitions":parts})
    if len(payload)>MAX_BYTES:
        raise ValueError("Dataset exceeds artifact limit; select a smaller scope")
    bank.db.execute("BEGIN IMMEDIATE")
    try:
        artifact=bank.put(payload)
        key=bank.register(kind="dataset",source_commit=source_commit,created_at=created_at,
            parents=sorted(records),artifacts=[artifact],metadata=manifest)
        bank.db.execute("COMMIT")
    except BaseException:
        bank.db.execute("ROLLBACK")
        raise
    return {"record":key,**manifest}
