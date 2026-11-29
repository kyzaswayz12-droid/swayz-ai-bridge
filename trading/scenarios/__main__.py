"""Swayz offline scenario research. Run each study on versioned inputs."""

import argparse
from pathlib import Path

from .common import catalog, cost_factor, write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog")

    def study(cmd):
        p = sub.add_parser(cmd)
        p.add_argument("--output", type=Path, required=True)
        return p

    hourly = study("hourly")
    hourly.add_argument("--candles", nargs="+", type=Path, required=True)
    cross = study("cross")
    cross.add_argument("--hourly-dir", type=Path, required=True)
    cross.add_argument("--btc-15m", type=Path, required=True)
    for p in (hourly, cross):
        p.add_argument("--fee-bps", type=float, required=True)
        p.add_argument("--friction-bps", type=float, required=True)
    micro = study("micro")
    micro.add_argument("--archive", nargs="+", type=Path, required=True)
    micro.add_argument("--sizes", type=float, nargs="+", required=True)
    for flag in ("coinbase-taker", "kraken-taker", "coinbase-maker", "kraken-maker"):
        micro.add_argument("--" + flag, type=float, required=True)
    daily, extra = study("daily"), study("extra")
    daily.add_argument("--basket", nargs="+")
    daily.add_argument("--crypto-symbols", nargs="*", default=["BTC-USD", "ETH-USD"])
    daily.add_argument(
        "--asset-cost", action="append", default=[], metavar="SYMBOL=BPS"
    )
    for p in (daily, extra):
        p.add_argument("--daily-dir", type=Path, required=True)
        p.add_argument("--fund-cost-bps", type=float, required=True)
        p.add_argument("--crypto-cost-bps", type=float, required=True)
    for flag in ("btc-15m", "release-bars", "real-yield"):
        extra.add_argument("--" + flag, type=Path, required=True)
    depth = study("depth")
    depth.add_argument("--depth-dir", type=Path, required=True)
    depth.add_argument("--trades-dir", type=Path, required=True)
    depth.add_argument("--sizes", type=float, nargs="+", required=True)
    depth.add_argument("--coinbase-taker", type=float, required=True)
    depth.add_argument("--kraken-taker", type=float, required=True)
    uk = study("sterling")
    uk.add_argument("--hourly-dir", type=Path, required=True)
    uk.add_argument(
        "--releases", type=Path, default=Path(__file__).with_name("uk_cpi_releases.csv")
    )
    uk.add_argument("--cost-bps", type=float, required=True)
    cap = study("capacity")
    cap.add_argument("--micro-results", type=Path, required=True)
    cap.add_argument("--fit-days", type=int, required=True)
    learner = study("learn-paired")
    learner.add_argument("--input", type=Path, required=True)
    learner.add_argument("--split", required=True)
    external = study("paired")
    external.add_argument("--input", type=Path, required=True)
    study("contract-check")
    study("register")
    args = parser.parse_args(argv)
    cmd = args.command
    if cmd == "catalog":
        for n, row in catalog().items():
            print(f"{n:03}  {row['name']} — {row['hypothesis']}")
        return
    out = args.output
    out.mkdir(parents=True, exist_ok=True)
    if cmd == "register":
        from .register import save_register

        rows = save_register(out)
        print(
            f"{len(rows)} registered, {sum(bool(r['results_file']) for r in rows)} with historical output"
        )
        return
    if cmd == "hourly":
        from .hourly import load, observations
        from .learning import fit_and_evaluate, hourly_report

        events, threshold = observations(
            load(args.candles), args.fee_bps, args.friction_bps
        )
        model, metrics, journal = fit_and_evaluate(events)
        events.to_csv(out / "events.csv.gz", index=False)
        journal.to_csv(out / "lessons.csv.gz", index=False)
        write_json(out / "metrics.json", metrics)
        write_json(out / "model.json", model)
        result = {
            "relative_volume_cutoff": threshold,
            "fee_bps_per_side": args.fee_bps,
            "friction_bps_per_side": args.friction_bps,
            "scenarios": hourly_report(events),
        }
    elif cmd == "micro":
        from .micro import micro_study

        result = micro_study(
            args.archive,
            args.sizes,
            {"coinbase": args.coinbase_taker, "kraken": args.kraken_taker},
            {"coinbase": args.coinbase_maker, "kraken": args.kraken_maker},
        )
    elif cmd == "cross":
        from .cross import cross_study

        result = cross_study(
            args.hourly_dir, args.btc_15m, args.fee_bps, args.friction_bps
        )
    elif cmd in ("daily", "extra"):
        rates = {"fund": args.fund_cost_bps, "crypto": args.crypto_cost_bps}
        for rate in rates.values():
            cost_factor(rate, 0)
        if cmd == "daily":
            from .portfolios import daily_study

            overrides = {
                s: float(f) for s, f in (v.split("=", 1) for v in args.asset_cost)
            }
            for fee in overrides.values():
                cost_factor(fee, 0)
            result = daily_study(
                args.daily_dir, rates, args.basket, args.crypto_symbols, overrides
            )
        else:
            from .additional import additional

            result = additional(
                args.daily_dir, args.btc_15m, args.release_bars, args.real_yield, rates
            )
    elif cmd == "depth":
        from .depth import depth_study

        result = depth_study(
            args.depth_dir,
            args.trades_dir,
            args.sizes,
            {"coinbase": args.coinbase_taker, "kraken": args.kraken_taker},
        )
    elif cmd == "sterling":
        from .sterling import sterling

        result = sterling(args.hourly_dir, args.releases, args.cost_bps)
    elif cmd == "capacity":
        from .capacity import fit_capacity

        result, judgments = fit_capacity(args.micro_results, args.fit_days)
        judgments.to_csv(out / "size-coverage-predictions.csv.gz", index=False)
    elif cmd == "learn-paired":
        from .paired_learning import learn_paired
        import pandas as pd

        model, result, journal = learn_paired(args.input, args.split)
        write_json(out / "paired-model.json", model)
        pd.DataFrame(journal).to_csv(out / "paired-lessons.csv.gz", index=False)
    elif cmd == "paired":
        from .evidence import load_jsonl

        result = load_jsonl(args.input)
    else:
        from .evidence import exercise_contracts

        result = exercise_contracts()
    path = out / f"{cmd}-results.json"
    write_json(path, result)
    print(path)


if __name__ == "__main__":
    main()
