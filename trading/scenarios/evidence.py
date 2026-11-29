"""Replay paired observations at their original size, currency and event time."""

import json
from collections import defaultdict
from math import isfinite

import pandas as pd

from .common import CUTOFF, catalog, summary

# Both elements in a pair are required, even when one evaluates to False.
# Fields describe information observable when the decision was taken. Native
# vendor records, thresholds used to derive flags, and prices belong in source.
CONDITIONS = {
    43: ("offers_cancelled_without_prints", "subsequent_buy_pressure_observed"),
    48: ("multilevel_bid_sweep", "depth_rebuilt_inside_fixed_window"),
    71: ("first_release_us_cpi_surprised", "price_confirmed_after_spread_settled"),
    72: ("payroll_unemployment_surprises_disagree", "initial_move_reversed"),
    73: ("rate_decision_differed_from_consensus", "post_decision_move_confirmed"),
    75: ("first_release_uk_cpi_surprised", "sterling_moved_and_gold_spread_settled"),
    76: ("first_release_retail_sales_surprised", "yield_reaction_agreed"),
    77: ("first_release_inventory_surprised", "oil_price_confirmed"),
    78: ("earnings_and_guidance_beat_prior_expectations", "post_open_price_confirmed"),
    79: ("positive_first_release_company_surprise", "initial_advance_failed"),
    85: (
        "uk_release_moved_both_sterling_pairs",
        "both_pairs_quoted_in_common_currency",
    ),
    87: ("index_etf_broke_out", "point_in_time_constituent_breadth_confirmed"),
    96: (
        "positive_first_release_earnings_surprises",
        "point_in_time_matched_basket_available",
    ),
    98: ("two_dated_contracts_and_rolls_known", "spread_outside_prior_seasonal_band"),
}


def stamp(record, key):
    value = pd.Timestamp(record[key])
    if pd.isna(value) or value.tzinfo is None:
        raise ValueError(f"{key} requires an explicit time zone")
    return value.tz_convert("UTC")


def net(leg):
    for key in ("gross_bps", "execution_cost_bps", "financing_paid_bps"):
        if type(leg[key]) not in (float, int) or not isfinite(leg[key]):
            raise ValueError(f"Invalid {key}")
    if leg["execution_cost_bps"] < 0:
        raise ValueError("Negative execution costs")
    # All components use the same initial allocated capital as denominator.
    return leg["gross_bps"] - leg["execution_cost_bps"] - leg["financing_paid_bps"]


def evaluate(records):
    cases = catalog()
    results = defaultdict(
        lambda: {
            "incomplete": 0,
            "condition_absent": 0,
            "policy": [],
            "control": [],
            "delta": [],
        }
    )
    seen = set()
    for row in records:
        sid = row["id"]
        if type(sid) is not int or sid not in cases:
            raise ValueError("Unknown scenario")
        attrs = (
            "event_id",
            "instrument",
            "venue",
            "unit",
            "currency",
            "source",
            "spec_version",
        )
        if any(not isinstance(row.get(k), str) or not row[k].strip() for k in attrs):
            raise ValueError(
                "Missing event identity, research definition or evidence provenance"
            )
        qty = row["quantity"]
        if type(qty) not in (float, int) or not isfinite(qty) or qty <= 0:
            raise ValueError("Quantity must be positive")
        group = (
            sid,
            row["instrument"],
            row["venue"],
            row["unit"],
            qty,
            row["currency"],
            row["spec_version"],
        )
        key = (group, row["event_id"])
        if key in seen:
            raise ValueError("Duplicate paired event")
        seen.add(key)
        decision, known, entry, exit_at = [
            stamp(row, k) for k in ("decision_at", "known_at", "entry_at", "exit_at")
        ]
        if not known <= decision <= entry < exit_at < CUTOFF:
            raise ValueError("Look-ahead, inverted window or sealed period")
        g = results[group]
        coverage = row.get("coverage")
        if coverage == "incomplete":
            g["incomplete"] += 1
            continue
        if coverage != "complete":
            raise ValueError("Unknown coverage")
        required = CONDITIONS.get(sid, ("registered_trigger",))
        facts = row["facts"]
        if any(type(facts.get(f)) is not bool for f in required):
            raise ValueError("Missing point-in-time trigger facts")
        if not all(facts[f] for f in required):
            g["condition_absent"] += 1
            continue
        a, b = net(row["policy"]), net(row["comparator"])
        g["policy"].append(a)
        g["control"].append(b)
        g["delta"].append(a - b)
    return [
        {
            "id": k[0],
            "instrument": k[1],
            "venue": k[2],
            "unit": k[3],
            "quantity": k[4],
            "currency": k[5],
            "spec_version": k[6],
            "incomplete": v["incomplete"],
            "condition_absent": v["condition_absent"],
            "policy_net": summary(v["policy"]),
            "comparator_net": summary(v["control"]),
            "paired_difference": summary(v["delta"]),
        }
        for k, v in sorted(results.items())
    ]


def load_jsonl(path):
    with path.open() as source:
        return evaluate(json.loads(line) for line in source if line.strip())


def exercise_contracts():
    """Known-answer controls. Synthetic outcomes never enter historical reports."""
    cases = catalog()
    checks = []
    for sid, fields in CONDITIONS.items():
        row = dict(
            id=sid,
            instrument="fixture",
            venue="fixture",
            unit="units",
            currency="USD",
            quantity=1.0,
            source="synthetic-contract-check",
            spec_version="example-v1",
            known_at="2020-01-01T08:59Z",
            decision_at="2020-01-01T09:00Z",
            entry_at="2020-01-01T09:01Z",
            exit_at="2020-01-01T11:00Z",
            facts=dict.fromkeys(fields, True),
            coverage="complete",
            policy=dict(gross_bps=40, execution_cost_bps=18, financing_paid_bps=-2),
            comparator=dict(gross_bps=20, execution_cost_bps=6, financing_paid_bps=0),
        )
        inputs = [
            dict(row, event_id="active"),
            dict(row, event_id="missing", coverage="incomplete"),
        ]
        inputs.extend(
            dict(row, event_id=f, facts={**row["facts"], f: False}) for f in fields
        )
        (result,) = evaluate(inputs)
        passed = (
            result["incomplete"] == 1
            and result["condition_absent"] == len(fields)
            and result["paired_difference"] == summary([10.0])
        )
        if not passed:
            raise RuntimeError(f"Scenario {sid} contract failed")
        checks.append(
            {
                "id": sid,
                "name": cases[sid]["name"],
                "facts": list(fields),
                "checks": len(inputs),
                "passed": True,
            }
        )
    return {"type": "synthetic input and accounting tests only", "scenarios": checks}
