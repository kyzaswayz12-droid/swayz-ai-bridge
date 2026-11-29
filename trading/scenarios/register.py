"""Generate a research ledger distinguishing studies, price proxies and data gaps."""

import csv
import json
from pathlib import Path

from .common import catalog
from .evidence import CONDITIONS

MODULES = {
    "depth": "five-level size and fill replay",
    "sterling": "timestamped UK CPI and two sterling pairs",
    "hourly": "BTC hourly price screen",
    "micro": "two-venue quotes and trade prints",
    "cross": "intraday cross-market price screen",
    "daily": "daily portfolio replay",
    "extra": "calendar, event or relative-value screen",
}


def register(folder):
    entries = {}
    for name, kind in MODULES.items():
        path = folder / f"{name}-results.json"
        if not path.is_file():
            continue
        obj = json.loads(path.read_text())
        if name == "micro":
            ids = {int(r["id"]) for r in obj["results"]}
        else:
            ids = set(map(int, obj["scenarios"]))
        for sid in ids:
            if sid in entries:
                raise ValueError(f"Conflicting output for {sid}")
            entries[sid] = (kind, path.name)
    paired = folder / "paired-results.json"
    if paired.is_file():
        for row in json.loads(paired.read_text()):
            n = int(row["id"])
            if row["paired_difference"]["n"] and n not in entries:
                entries[n] = ("audited paired observations", paired.name)
    with Path(__file__).with_name("evidence_plan.tsv").open() as source:
        plan = {int(r["id"]): r for r in csv.DictReader(source, delimiter="\t")}
    modelpath = folder / "metrics.json"
    learned = (
        set(json.loads(modelpath.read_text())["ids_with_training"])
        if modelpath.is_file()
        else set()
    )
    return [
        dict(
            id=n,
            name=r["name"],
            hypothesis=r["hypothesis"],
            comparator=r["comparator"],
            required_evidence=r["required_evidence"],
            historical_screen=entries.get(n, ("pending", ""))[0],
            results_file=entries.get(n, ("", ""))[1],
            return_and_downside_model=n in learned,
            next_measurement=plan.get(n, {}).get("measurement_needed", ""),
            known_failure_mode=plan.get(n, {}).get("failure_mode", ""),
            additional_required_facts=" + ".join(CONDITIONS.get(n, ())),
        )
        for n, r in catalog().items()
    ]


def save_register(folder):
    rows = register(folder)
    with (folder / "scenario-register.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    return rows
