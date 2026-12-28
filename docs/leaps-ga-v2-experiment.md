# LEAPS GA V2 research branch

**Experiment only.** V1 Worker/Python defaults and live LEAPS signal/preset semantics are not changed. V2 must be explicitly selected in Parameter Lab (fixed capital only); saving V2 results to live presets is disabled. Do not merge or deploy this branch until the remaining execution-model questions and real option quote validation are addressed.

## Changes

- Reuse V1 rolling high / Bollinger entry detection and Black-Scholes price proxy (190 DTE, 1.10 strike, 40% constant IV, 5% rate).
- Cache entry groups, per-entry forward option ROI paths, bounded sell plans, and metrics inside each dataset evaluator. Candidate evaluation uses daily marked NAV = cash + open option value, not cash alone.
- Trade allocation remains a percentage of **initial** capital; V1 global cooldown convention (one entry per date, next eligible strictly after cooldown date). Sell proceeds precede new buys; tie-break by composite score then symbol. Sell fractions refer to original position; stage 2 remains independently triggerable. V2 exits at the first available session on/after 130 calendar days, not an invented sale when data ends. Sample-end open positions are marked, with last observed prices carried forward.
- Candidate-local RNG (seed returned), finite validated custom lattice, bounded dedup, exact unique candidate cap; all evaluated candidates participate in ranking. First half uses balanced drawdown/entry-mode islands, second half favors stronger islands with continued exploration. Local mutations plus random immigrants. Random baseline uses same group balancing, evaluator and budget.
- Fitness for a single window: ending NAV / initial NAV × exp(-risk_penalty × max drawdown fraction). Robust mode partitions the training period into chronological blocks (normally 3; shortened when period too short), fresh cash for each; geometric blend of mean and worst block log fitness. Train max-drawdown constraint is optional and applies to the full window and every block. Infeasible candidates rank below feasible candidates; negative score = drawdown violation in percentage points. No promise that unseen drawdown respects this limit. Costs are configurable per-side bps of option value; default zero for comparison.
- Correct symbol attribution, common start/end CAGR, daily NAV chart, no candidate-specific filtering at the end, opt-in API and V2-only UI controls. No change to real-signal or worker paths.

## Frozen real-price comparison (2026-12-28)

Data source: existing BoolReminder Longbridge price-only endpoint, adjusted daily underlying closes; AAPL.US, AMZN.US, NVDA.US, TSLA.US, 1755 daily observations per symbol from 2020-01-02 to 2026-12-24, no failed symbols. Warmup uses 2020; training starts 2021-01-01. Train ends 2023-12-31 or 2024-12-31; forward holdout runs from next date to 2026-12-24. Winners are selected only on their training windows, then replayed with identical V2 corrected NAV accounting and fresh cash. The two holdouts overlap; these are six seed × cut combinations, **not six independent markets**. Seeds 7, 29, 71, population 30 × generations 15. V1 score is as originally shipped; reevaluate its chosen parameters via the same corrected evaluator as V2 for fair reported portfolio metrics. Timing is local Python wall time, **not** comparison with web Worker. V1's repeated calls and unique counts differ from V2.

| Search / scoring | Median time (s) | Median unique candidates | Median holdout ROI | Median holdout max DD | Worst holdout ROI | Positive runs |
|---|---:|---:|---:|---:|---:|---:|
| V1 (original Python) | 39.877 | 369 | -68.64% | 94.57% | -78.33% | 1/6 |
| V2 balanced random | 0.720 | 450 | +151.38% | 85.93% | -0.47% | 5/6 |
| V2 islands, single window | 0.748 | 450 | +79.36% | 94.55% | -90.17% | 3/6 |
| V2 islands, 3 time blocks | 1.639 | 450 | +174.28% | 88.17% | +22.62% | 6/6 |

These retrospective results suggest the caching is the clear engineering win (~24× for the robust variant vs V1 Python). Search alone is not the answer: balanced random beat single-window islands on these holdouts; multi-block scoring still produces unacceptably large drawdowns. Additional exploratory stress case: robust scoring, a 40% training MDD limit and 100 bps per-side cost, same folds/seeds, yielded +60.15% median holdout ROI, 27.90% median holdout MDD, -10.84% worst holdout ROI, 36.94% largest holdout MDD, 5/6 positive. All six winners met training constraint. This scenario was investigated after the initial results, so it is **not confirmation on an untouched validation set**. Do not choose a trading parameter from this table.

## Reproduction and test notes

Run with Python from the project's normal virtual environment, from the branch root. Download price-only data through the existing authorized service, store the JSON locally in `.research/longbridge_prices.json` (ignored; no quote data or credentials committed).

```bash
python -m scripts.benchmark_leaps_ga_v2 --prices .research/longbridge_prices.json --output .research/benchmark.json
python -m scripts.benchmark_leaps_ga_v2 --prices .research/longbridge_prices.json --engines robust --output .research/robust.json
python -m scripts.benchmark_leaps_ga_v2 --prices .research/longbridge_prices.json --engines robust --max-drawdown-limit 40 --cost-bps 100 --output .research/stress.json
python -m unittest test_leaps_ga_v2 test_leaps_ga_v2_api test_leaps_option_ga test_leaps_parity test_leaps_engine_alignment
node test_leaps_ga_engine.js
```

Local test results: 67 LEAPS Python tests incl. 11 new V2/API tests passed; 210 JS engine tests passed. The original `test_ga.sh` 7 of 8 groups passed directly. Its E2E group contacted macOS Control Center on port 5000 (403, not the app); the exact 10 E2E tests then passed using an isolated Flask test client, the frozen quote feed and temporary test presets. Existing stock GA suite has one intentionally skipped cancellation test. Page GET and V1/V2 POST passed using Flask test client; rendered inline JS passed Node syntax checking. No production deployment or online mutation performed.

## Remaining before adoption

- Use a larger, predeclared, non-survivorship-biased universe and truly untouched forward data. Compare repeated parameter plateaus, not the single best seed. Test real option quotes/strikes/expiry, variable IV and bid/ask, commissions, integer contract sizing, market holidays/liquidity. Black-Scholes proxy on adjusted underlying closes, same-close signals and fills, simplified fractional positions, no dividend/IV changes are research assumptions, not executable returns.
- Current V2 caches at path/plan level, not across requests; backend CPU limits and front-end Worker portability are separate next steps. Keep V1 signals unchanged until an explicit migration and parity decision.
