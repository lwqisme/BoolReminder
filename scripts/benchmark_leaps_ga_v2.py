#!/usr/bin/env python3
"""Offline V1/V2/random benchmark on one frozen price packet.

Example:
    python -m scripts.benchmark_leaps_ga_v2 --prices .research/longbridge_prices.json
The packet is intentionally not committed. Each fold starts with fresh cash;
train never sees later closes. Test is a forward replay of the frozen winner.
"""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
from time import perf_counter

from drawdown.leaps_option_ga import LeapsEvolutionConfig, LeapsIndividual
from drawdown.leaps_option_eval import evolve_leaps_parameters
from drawdown.leaps_option_ga_v2 import Evaluator, evolve_leaps_parameters_v2

_FIELDS = ("drawdown_threshold_pct", "entry_mode", "stage1_days", "stage1_profit",
           "stage1_sell", "stage2_days", "stage2_profit", "stage2_sell", "position_pct", "cooldown_days")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prices", required=True)
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--splits", nargs="+", default=["2023-12-31", "2024-12-31"])
    parser.add_argument("--end", default="2026-12-24")
    parser.add_argument("--seeds", nargs="+", type=int, default=[7, 29, 71])
    parser.add_argument("--engines", nargs="+", choices=["v1", "random", "islands", "robust"], default=["v1", "random", "islands"])
    parser.add_argument("--population", type=int, default=30)
    parser.add_argument("--generations", type=int, default=15)
    parser.add_argument("--risk-penalty", type=float, default=1.0)
    parser.add_argument("--cost-bps", type=float, default=0)
    parser.add_argument("--max-drawdown-limit", type=float)
    parser.add_argument("--output")
    args = parser.parse_args()
    packet = json.loads(Path(args.prices).read_text())
    series = {s: [(date.fromisoformat(d), float(p)) for d, p in pts]
              for s, pts in packet.get("price_series_by_symbol", packet).items()}
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    report = {"symbols": {s: len(pts) for s, pts in series.items()},
              "start": args.start, "end": args.end, "risk_penalty": args.risk_penalty,
              "cost_bps": args.cost_bps, "max_drawdown_limit": args.max_drawdown_limit, "rows": []}
    for split_str in args.splits:
        split = date.fromisoformat(split_str)
        validation_start = split + timedelta(days=1)
        train = {s: [(d, p) for d, p in pts if d <= split] for s, pts in series.items()}
        corrected_train = Evaluator(train, start=start, end=split, risk_penalty=args.risk_penalty, cost_bps=args.cost_bps)
        validation = Evaluator(series, start=validation_start, end=end,
                               risk_penalty=args.risk_penalty, cost_bps=args.cost_bps)
        for seed in args.seeds:
            cfg = LeapsEvolutionConfig(population_size=args.population, generations=args.generations, seed=seed)
            for engine in args.engines:
                t = perf_counter()
                if engine == "v1":
                    result = evolve_leaps_parameters(train, cfg, min_entry_date=start)
                else:
                    result = evolve_leaps_parameters_v2(train, cfg, min_entry_date=start, end_date=split,
                        risk_penalty=args.risk_penalty, cost_bps=args.cost_bps,
                        search="islands" if engine == "robust" else engine, robust_folds=3 if engine == "robust" else 1,
                        max_drawdown_limit=args.max_drawdown_limit)
                elapsed = perf_counter() - t
                winner = LeapsIndividual(**{field: result["best"][field] for field in _FIELDS})
                row = {"engine": engine, "split": split_str, "seed": seed, "seconds": round(elapsed, 3),
                       "unique_evaluated": result["total_evaluated"], "params": winner.to_params_dict(),
                       "native_train": {k: result["best"].get(k) for k in ("fitness", "total_roi", "max_drawdown_pct", "max_drawdown_constraint_met")},
                       "train": corrected_train.evaluate(winner),
                       "holdout": validation.evaluate(winner)}
                report["rows"].append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                if args.output:
                    Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
