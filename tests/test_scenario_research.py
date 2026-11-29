import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")

from trading.scenarios.common import CUTOFF, catalog, cost_factor
from trading.scenarios.depth import walk
from trading.scenarios.evidence import CONDITIONS, evaluate, exercise_contracts
from trading.scenarios.fetch_bars import restrict
from trading.scenarios.hourly import load
from trading.scenarios.micro import micro_study
from trading.scenarios.portfolios import replay


def external():
    return dict(
        id=43,
        event_id="one",
        instrument="BTC/USD",
        venue="sample",
        unit="BTC",
        currency="USD",
        quantity=0.25,
        source="fixture",
        spec_version="v1",
        coverage="complete",
        known_at="2020-01-01T00:00Z",
        decision_at="2020-01-01T00:01Z",
        entry_at="2020-01-01T00:02Z",
        exit_at="2020-01-01T00:03Z",
        facts=dict.fromkeys(CONDITIONS[43], True),
        policy=dict(gross_bps=14, execution_cost_bps=2, financing_paid_bps=-3),
        comparator=dict(gross_bps=10, execution_cost_bps=1, financing_paid_bps=0),
    )


def test_catalog_and_contract_controls():
    assert sorted(catalog())[:100] == list(range(1, 101))
    assert all(
        r["name"] and r["hypothesis"] and r["comparator"] for r in catalog().values()
    )
    assert all(r["passed"] for r in exercise_contracts()["scenarios"])


def test_paired_results_keep_sizes_and_unauditable_events():
    a = external()
    rows = evaluate(
        [a, dict(a, quantity=3), dict(a, event_id="missing", coverage="incomplete")]
    )
    assert len(rows) == 2
    assert rows[0]["incomplete"] == 1
    assert rows[0]["paired_difference"]["mean_bps"] == 6
    assert rows[0]["policy_net"]["n"] == 1
    with pytest.raises(ValueError, match="Duplicate"):
        evaluate([a, a])


@pytest.mark.parametrize(
    "override",
    [
        {"known_at": "2020-01-02T00:00Z"},
        {"exit_at": CUTOFF.isoformat()},
        {"entry_at": "2020-01-01T00:02"},
        {"quantity": 0},
        {"facts": {}},
        {"coverage": "unknown"},
    ],
)
def test_paired_input_boundaries(override):
    with pytest.raises(ValueError):
        evaluate([dict(external(), **override)])


def test_walk_five_levels_at_requested_size():
    df = pd.DataFrame(
        {
            f"asks[{i}].{k}": [v]
            for i in range(5)
            for k, v in (("price", 100 + i), ("amount", 0.5))
        }
    )
    assert walk(df, "asks", 0.25).iat[0] == 100
    assert walk(df, "asks", 1).iat[0] == 100.5
    assert pd.isna(walk(df, "asks", 3).iat[0])


def test_cash_portfolio_and_fees():
    dates = pd.date_range("2020-01-01", periods=3, tz="UTC")
    op = pd.DataFrame({"x": [100, 100, 100]}, index=dates)
    target = pd.DataFrame({"x": [1, 1, 1]}, index=dates)
    assert replay(op, target, [0.01], dates[0], dates[-1] + pd.Timedelta(days=1))[
        "total_net_pct"
    ] == pytest.approx(-1.98, abs=0.001)
    assert cost_factor(0, 0) == 1
    with pytest.raises(ValueError):
        cost_factor(-2, 0)


def test_duplicate_and_sealed_input_rejected(tmp_path):
    frame = pd.DataFrame(
        [
            dict(
                bucket_start_seconds=int(CUTOFF.timestamp()),
                open=4,
                high=5,
                low=3,
                close=4,
                volume=1,
            )
        ]
    )
    p = tmp_path / "input.csv"
    frame.to_csv(p, index=False)
    with pytest.raises(ValueError):
        load([p])
    with pytest.raises(ValueError):
        micro_study([], [-1], {}, {})


def test_vendor_range_strips_appended_quote():
    start = pd.Timestamp("2020-01-01T00:00Z")
    end = start + pd.Timedelta(days=1)
    raw = {
        "timestamp": [int(start.timestamp()), int(end.timestamp())],
        "meta": {},
        "indicators": {"quote": [{"open": [3, 99]}]},
    }
    assert restrict(raw, start, end)["indicators"]["quote"][0]["open"] == [3]


def test_capacity_never_fits_later_day(tmp_path):
    import json
    from trading.scenarios.capacity import fit_capacity

    groups = [
        dict(
            day=f"2020-01-0{d}",
            id=41,
            venue="sample",
            size_units=3,
            arm="signal",
            eligible=10,
            priced=9 if d == 3 else 1,
        )
        for d in (1, 2, 3)
    ]
    p = tmp_path / "micro.json"
    p.write_text(json.dumps({"daily_groups": groups}))
    metrics, journal = fit_capacity(p, 2)
    assert metrics["later_days"] == ["2020-01-03"]
    assert journal.iloc[0].tree_fraction == pytest.approx(0.1)


def test_paired_learner_purges_boundary(tmp_path):
    import json
    from trading.scenarios.paired_learning import learn_paired

    before = external()
    crossing = dict(before, event_id="cross", exit_at="2020-01-02T00:00Z")
    later = dict(
        before,
        event_id="later",
        known_at="2020-01-02T00:01Z",
        decision_at="2020-01-02T00:02Z",
        entry_at="2020-01-02T00:03Z",
        exit_at="2020-01-02T00:04Z",
    )
    p = tmp_path / "paired.jsonl"
    p.write_text(
        "\n".join(
            json.dumps(r)
            for r in (before, dict(before, event_id="two"), crossing, later)
        )
    )
    _, metrics, journal = learn_paired(p, "2020-01-02T00:00Z")
    assert metrics["fit"] == 2 and metrics["boundary_purged"] == 1
    assert [j["event_id"] for j in journal] == ["later"]
