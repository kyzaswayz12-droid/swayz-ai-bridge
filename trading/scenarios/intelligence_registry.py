"""Append-only offline model registry; no deployment or strategy selection."""
import json
from hashlib import sha256
from .intelligence_evidence import canonical
from .intelligence_economics import chronological_split
from .intelligence_models import POLICY
from . import intelligence_regimes

DAY = 86400


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS intelligence_models(
        model_id TEXT PRIMARY KEY, scope TEXT NOT NULL, cutoff INTEGER NOT NULL,
        artifact TEXT NOT NULL, UNIQUE(scope,cutoff))""")
    for action in ("UPDATE","DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS intelligence_models_{action.lower()}_guard
            BEFORE {action} ON intelligence_models BEGIN
            SELECT RAISE(ABORT,'append-only model registry'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS intelligence_models_insert_guard
        BEFORE INSERT ON intelligence_models WHEN EXISTS(
        SELECT 1 FROM intelligence_models WHERE model_id=NEW.model_id
        OR (scope=NEW.scope AND cutoff=NEW.cutoff))
        BEGIN SELECT RAISE(ABORT,'duplicate model'); END""")


def load(raw):
    model=json.loads(raw)
    identity=model.pop("model_id")
    if sha256(canonical(model).encode()).hexdigest()!=identity:
        raise ValueError("model digest mismatch")
    model["model_id"]=identity
    return model


def refit(db, now):
    """Explicitly invoked research fit, at most once per UTC date per scope.

    Uses only evidence observed by now; existing training and refit floors apply.
    No timer or automatic model promotion is installed.
    """
    setup(db)
    created=[]
    for scope, split in chronological_split(db,now,now+1).items():
        rows=split["train"]
        last=db.execute("""SELECT cutoff,artifact FROM intelligence_models
            WHERE scope=? ORDER BY cutoff DESC LIMIT 1""",(scope,)).fetchone()
        if last:
            previous=load(last[1])
            if now//DAY<=last[0]//DAY:
                continue
            new=sum(r["observed_at"]>last[0] and r["inputs"]["issued"]>=last[0]
                    for r in rows)
            if new<POLICY["training"]["min_new_for_refit"]:
                continue
        model=intelligence_regimes.fit(rows,now)
        if model is None:
            continue
        db.execute("INSERT INTO intelligence_models VALUES(?,?,?,?)",
                   (model["model_id"],scope,now,canonical(model)))
        created.append(model["model_id"])
    return created


def review(db, as_of, embargo_seconds=0):
    """Score stored models on later evidence; report only, no winner selection."""
    if embargo_seconds<0:
        raise ValueError("negative embargo")
    results=[]
    for scope,cutoff,raw in db.execute("""SELECT scope,cutoff,artifact
        FROM intelligence_models WHERE cutoff<? ORDER BY cutoff,scope""",(as_of,)):
        model=load(raw)
        if model["scope"]!=scope or model["cutoff"]!=cutoff:
            raise ValueError("registry metadata mismatch")
        split=chronological_split(db,cutoff,as_of,embargo_seconds).get(scope,{"test":[]})
        results.append(intelligence_regimes.evaluate(model,split["test"]))
    return results
