"""Replay an offline, frozen preview price_only response. No credentials or live writes.

Example: python -m scripts.benchmark_leaps_ga_v4 .research/short.json --start 2024-01-01
"""
import argparse
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

from drawdown import leaps_option_ga_v3 as v3
from drawdown import leaps_option_ga_v4 as v4
from drawdown.leaps_option_ga import LeapsEvolutionConfig

SYMBOLS = {"QQQ.US", "GOOGL.US", "TSLA.US", "TSM.US"}


def audit_v3(data, cfg, start, end):
    """Observe V3's unchanged training calls. Do not feed any diagnostics back."""
    windows, _, _ = v3._periods(start, end)
    full = (start, windows[-1][1])
    cache = {bounds: {} for bounds in [*windows, full]}

    class Audit(v3.Evaluator):
        def evaluate(self, ind, **kwargs):
            result = super().evaluate(ind, **kwargs)
            bucket = cache.get((self.start, self.end))
            if bucket is not None and len(bucket) < 450:
                bucket[ind.key] = result
            return result

    with patch.object(v3, "Evaluator", Audit):
        result = v3.evolve_leaps_parameters_v3(data, cfg, min_entry_date=start, end_date=end,
                                               risk_penalty=2., cost_bps=100., max_drawdown_limit=40.)
    counts = Counter()
    assert len(cache[full]) == result["total_evaluated"]
    for k, metrics in cache[full].items():
        blocks = [cache[b][k] for b in windows]
        scores = [v3._log_score(x, cfg.total_capital, (b-a).days/365.25, 2.)
                  for x, (a, b) in zip(blocks, windows)]
        score = .5 * median(scores) + .5 * min(scores)
        support = metrics["trade_count"] >= 6 and min(x["trade_count"] for x in blocks) >= 1
        risk = max(x["max_drawdown_pct"] for x in [metrics, *blocks]) <= 40.
        counts["profitable"] += metrics["total_roi"] > 0
        counts["positive_return_nonpositive_score"] += metrics["total_roi"] > 0 and score <= 0
        counts["support_and_risk_pass"] += support and risk
        counts["positive_and_support_and_risk_pass"] += support and risk and metrics["total_roi"] > 0
        counts["nonpositive_score"] += score <= 0
        counts["both_blocks_profitable"] += min(x["total_roi"] for x in blocks) > 0
    assert counts["nonpositive_score"] == result["v3_report"]["training_rejection_counts"]["nonpositive_score"]
    result["training_audit"] = dict(counts)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("prices", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 29))
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date(2026, 12, 28))
    args = parser.parse_args()
    packet = json.loads(args.prices.read_text())
    assert packet["success"] and not packet.get("failed_symbols")
    assert set(packet["price_series_by_symbol"]) == SYMBOLS
    data = {s: [(date.fromisoformat(d), float(p)) for d, p in bars
                if args.start - timedelta(days=365) <= date.fromisoformat(d) <= min(args.end, args.cutoff)]
            for s, bars in packet["price_series_by_symbol"].items()}
    cfg = LeapsEvolutionConfig(population_size=30, generations=15, seed=7, total_capital=10000.)
    results = {}
    for version in ("v3", "v4", "guarded"):
        t = perf_counter()
        if version == "v3":
            r = audit_v3(data, cfg, args.start, args.end)
        else:
            r = v4.evolve_leaps_parameters_v4(data, cfg, min_entry_date=args.start, end_date=args.end,
                                              complete_through=args.cutoff, max_drawdown_limit=40.,
                                              cost_bps=100., guarded=version == "guarded")
        r["elapsed"] = round(perf_counter()-t, 4)
        r["packet_hash"] = v4._digest(data)
        results[version] = r
        print(version, r["total_evaluated"], r["elapsed"], r.get("v4_report", r.get("v3_report"))["status"])
        if version == "v3":
            print(r["v3_report"]["training_rejection_counts"], r["training_audit"])
        else:
            report = r["v4_report"]
            assert report["data_hash"] == results["v3"]["packet_hash"]
            print(report["training"]["counts"], report["walk_forward"])
            for f in report["folds"]:
                print(f["test_window"], f["status"], f["test"]["total_roi"],
                      f["test"]["max_drawdown_pct"], f["test"]["trade_count"], f["benchmark"])
            print("H / sealed", [(h["status"], h["total_roi"], h["max_drawdown_pct"], h["trade_count"])
                                  if h else None for h in (report["holdout"], report["unseen_symbol_holdout"])])
    path = args.prices.with_suffix(".comparison.json")
    path.write_text(json.dumps(results, allow_nan=False, ensure_ascii=False))


if __name__ == "__main__":
    main()
