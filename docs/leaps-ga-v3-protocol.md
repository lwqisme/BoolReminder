# LEAPS V3 anti-overfitting experiment protocol

Predeclared before fetching the new universe and inspecting the new holdout.

- Research only; same fixed-IV Black-Scholes proxy and fixed-capital portfolio simulation as V2. No production signal/strategy changes.
- Chronological 55% training, 20% validation, 25% forward holdout; two equal training blocks. Each block/window at least 190 calendar days; fresh cash per block. Earlier prices warm indicators, never future closes.
- Fixed coarse stratified random search, at most 450 unique candidates (no score-directed breeding). Use training block median/worst penalized log growth and shrink positive scores with small trade counts. Training full + blocks must meet drawdown ceiling; >=6 trades across full train, each block active.
- Up to 10 train candidates undergo one-step neighborhood perturbations; >=60% of neighbors must pass support, return/penalty and drawdown gates with positive median score. Rank on training plateau score only. Check <=5 stable candidates in that order, accept first passing validation (>=2 trades, positive penalized score, within drawdown ceiling), not the maximum validation return.
- Freeze winner and run exactly one time holdout. Report failure or no candidate, not a fallback fitted winner. If >=4 symbols, reserve deterministic hash-selected 25% symbols from all training/validation and report independent-symbol forward replay separately. No reranking by holdout.
- Defaults: seed 7, 450 candidates, risk penalty 2, 100 bps per side, maximum drawdown 40%. The default cost and risk are scenario assumptions, not estimates of actual option fills.
- New benchmark: fixed broad and sector index ETF symbols SPY.US, QQQ.US, IWM.US, XLF.US, XLE.US, XLV.US, XLI.US, XLY.US. Start 2018-01-01; end 2026-12-24; one seed 7. Compare V2 with the same development symbols/data through validation end, same fee/risk/DD/budget. Report exactly one forward replay and unseen-symbol replay of each frozen winner (or no winner); never tune V3 after inspecting these results.
- Prior 4 technology-stock packet was already used in V2 research and is not independent evidence. User-selected symbols, survival bias, fixed-IV pricing, close execution, fractional contracts and ignorance of spreads/liquidity prevent claiming practical profitability. Repeated runs/changed settings after seeing a holdout consume its independence. Real prospective validation requires a new future period and real option quotes.

## Observed results (frozen 2026-12-24 packet; no retuning)

All eight requested symbols returned 2,509 daily closes, including warmup
2017-01-03 to 2026-12-24; no failed symbols. The fixed hash reserved XLV.US
and XLY.US. Chronological windows:

| Role | Dates |
|---|---|
| Train 1 | 2018-01-01 to 2020-06-20 |
| Train 2 | 2020-06-21 to 2022-12-09 |
| Validation | 2022-12-10 to 2024-09-25 |
| Forward holdout | 2024-09-26 to 2026-12-24 |

V3: 450 search candidates, 595 unique training evaluations including
neighborhood perturbations; 10 train shortlist entries stable, five examined
in the validation gate. **All five had insufficient trades and non-positive
risk-adjusted score; no candidate qualified. The holdout was not evaluated.**
The experiment refused to manufacture a champion. Approx. 3.17s on Mac M2.

V2: 450 train+validation candidates, approx. 3.78s. Its chosen candidate
reported +57.87% development-period ROI, 6.46% drawdown, seven trades. In
both the forward time holdout and unseen-symbol holdout it made **zero
trades** (+0%, 0% drawdown). This is not evidence of profitable generalization.
The same cost, risk and drawdown assumptions were used. This comparison
does not prove V3 more profitable. It demonstrates conservative rejection.

For reproducibility: `python -m scripts.benchmark_leaps_ga_v3 --prices .research/etf_prices.json --output .research/etf_v3_benchmark.json`.
The input and complete result are retained locally, ignored by Git.
Do not rerun with adjusted gates and call the same holdout independent.

## Regression checks

150 LEAPS unittest cases passed (including six V3 tests and existing V1/V2
tests), 58 general GA unit tests with one pre-existing skip, seven frontend
JS suites passed (including 210 LEAPS engine tests and 32 tooltip tests),
and all ten original GA E2E cases passed through a local isolated Flask
test client with frozen price fixtures. The latter avoids macOS' native
port 5000 conflict; it tests API handlers/worker lifecycle rather than
production network transport. Rendered inline JS passed Node syntax checks.

## Diagnostic-only results UI

Every run reports overlapping training rejection counts and the five closest training candidates (ordered by failed gate count, then existing training fitness), full and block metrics, parameters, and individual reasons. Neighborhood and validation checks are displayed in actual training/check order only. The extra diagnostic rows reuse already evaluated metrics; no winner, holdout evaluation, search policy, or trade execution semantics change. Diagnostic candidates cannot become live presets.
