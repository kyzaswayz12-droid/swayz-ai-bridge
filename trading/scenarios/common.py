import csv
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from trading.pretraining import FINAL_TEST_FROM

CUTOFF = pd.Timestamp(FINAL_TEST_FROM, tz="UTC")
SPLIT = pd.Timestamp("2024-01-01", tz="UTC")
START = pd.Timestamp("2018-01-01", tz="UTC")
FEEDS = {
    "H": "Hourly OHLCV with complete lookbacks",
    "T": "Timestamped trade prints, sizes and prices",
    "I": "Intraday instrument data at the specified session resolution and calendar",
    "B": "Receipt-timed quotes, trade direction and sufficient book depth",
    "O": "Order-level cancellations distinguishable from executions",
    "V": "Synchronized executable books from both venues, latency and size",
    "X": "Point-in-time synchronized cross-market series",
    "E": "First-release timestamp, prior consensus and contemporaneous instrument prices",
    "U": "Point-in-time universe, sector membership and tradable quotes",
    "P": "Both legs, borrow availability, financing and contemporaneous quotes",
    "D": "Aligned daily asset prices and a cash benchmark",
    "F": "Contract-specific quotes, maturities, seasonal history and roll costs",
}


def catalog():
    with Path(__file__).with_name("catalog.tsv").open() as source:
        rows = list(csv.DictReader(source, delimiter="\t"))
    ids = [int(row["id"]) for row in rows]
    if ids[:100] != list(range(1, 101)) or ids != sorted(set(ids)):
        raise ValueError("Scenario IDs must be unique, ordered, and complete")
    return {int(r["id"]): {**r, "required_evidence": FEEDS[r["feed"]]} for r in rows}


def fingerprint(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def cost_factor(fee, friction):
    if not all(np.isfinite(x) and 0 <= x < 10000 for x in (fee, friction)):
        raise ValueError("Per-side costs must be finite basis points in [0, 10000)")
    a, b = fee / 10000, friction / 10000
    return (1 - a) * (1 - b) / ((1 + a) * (1 + b))


def write_json(path, obj):
    payload = json.dumps(obj, indent=2, allow_nan=False) + "\n"
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    Path(tmp.name).replace(path)


def summary(values):
    values = pd.Series(values, dtype=float).dropna()
    if values.empty:
        return {"n": 0}
    return {
        "n": len(values),
        "mean_bps": round(values.mean(), 3),
        "median_bps": round(values.median(), 3),
        "p10_bps": round(values.quantile(0.10), 3),
        "win_fraction": round((values > 0).mean(), 4),
    }
