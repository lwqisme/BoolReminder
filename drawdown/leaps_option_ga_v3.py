"""V3: a deliberately less adaptive research search with a sealed forward test.

Only the training data drives scoring and parameter neighbourhood checks.
Validation is a fixed-size pass/fail gate, never a second maximization. The
forward holdout (and optional unseen symbols) is evaluated once on the frozen
winner. Changing settings after seeing a holdout turns it into development data.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import asdict
from datetime import timedelta
import hashlib
import math
import random
from statistics import median

from drawdown.leaps_option_ga import LeapsEvolutionConfig, LeapsParamRanges
from drawdown.leaps_option_ga_v2 import Evaluator, SearchSpace, _FIELDS

# Economically interpretable lattice, not single-day or 0.1%-precision fitting.
_STEPS = dict(stage1_days=5, stage2_days=10, stage1_profit=10, stage2_profit=10,
              stage1_sell=10, stage2_sell=10, position_pct=5, cooldown_days=5)
_MIN_WINDOW = 190
_MIN_TRAIN_TRADES = 6
_MIN_VALIDATION_TRADES = 2
_SHORTLIST = 10
_VALIDATION_CAP = 5


class CoarseSpace(SearchSpace):
    def __init__(self, ranges):
        super().__init__(ranges)
        for name, step in _STEPS.items():
            grid = self.grids[name]
            self.grids[name] = sorted(set([grid[0], grid[-1]] +
                                          [v for v in grid if abs(v / step - round(v / step)) < 1e-9]))
        self.days1 = [x for x in self.grids["stage1_days"] if x < self.grids["stage2_days"][-1]]
        self.profits1 = [x for x in self.grids["stage1_profit"] if x > self.grids["stage2_profit"][0]]
        if not self.days1 or not self.profits1:
            raise ValueError("V3 range cannot satisfy ordered stages on coarse grid")

    def neighbors(self, ind):
        group = (ind.drawdown_threshold_pct, ind.entry_mode)
        values = [getattr(ind, name) for name in _FIELDS]
        results = {}
        for i, name in enumerate(_FIELDS):
            grid = self.grids[name]
            ix = bisect_left(grid, values[i])
            for j in (ix-1, ix+1):
                if 0 <= j < len(grid):
                    v = list(values)
                    v[i] = grid[j]
                    cand = self.repair(group, v)
                    if cand.key != ind.key:
                        results[cand.key] = cand
        dd = self.grids["drawdown_threshold_pct"]
        ix = bisect_left(dd, group[0])
        for j in (ix-1, ix+1):
            if 0 <= j < len(dd):
                cand = self.repair((dd[j], group[1]), values)
                results[cand.key] = cand
        return list(results.values())


def _periods(start, end):
    days = (end-start).days+1
    train_days = int(days*.55)
    validation_days = int(days*.20)
    if min(train_days//2, validation_days, days-train_days-validation_days) < _MIN_WINDOW:
        raise ValueError("V3 requires about 2.6 years of dates: train 55%, validation 20%, holdout 25%, each >=190 days")
    train_end = start+timedelta(days=train_days-1)
    val_start = train_end+timedelta(days=1)
    val_end = val_start+timedelta(days=validation_days-1)
    mid = start+timedelta(days=train_days//2-1)
    return ((start, mid), (mid+timedelta(days=1), train_end)), (val_start, val_end), (val_end+timedelta(days=1), end)


def _public_metrics(metrics):
    return {k:v for k,v in metrics.items() if k not in {"trade_details", "nav_curve"}}


def _log_score(m, capital, years, risk_penalty):
    raw = (math.log(max(m["final_equity"]/capital, 1e-12))
           - risk_penalty*m["max_drawdown_pct"]/100) / years
    # Do not credit a few lucky trades as much as a supported positive result.
    # Losses are not shrunk away.
    return raw * m["trade_count"]/(m["trade_count"]+4) if raw > 0 else raw


def _window(e):
    return {"start":e.start.isoformat(),"end":e.end.isoformat()}


def evolve_leaps_parameters_v3(series, config=None, param_ranges=None, *,
                               min_entry_date=None, end_date=None,
                               risk_penalty=2.0, cost_bps=100.0,
                               max_drawdown_limit=40.0):
    config = config or LeapsEvolutionConfig()
    if config.capital_mode != "fixed":
        raise ValueError("LEAPS GA V3 only supports fixed capital")
    if not 1 <= config.population_size <= 500 or not 1 <= config.generations <= 500:
        raise ValueError("V3 population/generations out of range")
    requested_budget = config.population_size*config.generations
    # Bound optimizer degrees of freedom; larger requested budgets do not get
    # more opportunities to find a historical fluke.
    budget = min(requested_budget, 450)
    if not math.isfinite(max_drawdown_limit) or not 0 < max_drawdown_limit <= 100:
        raise ValueError("V3 drawdown limit must be in (0,100]")
    if not series or any(not pts for pts in series.values()):
        raise ValueError("V3 needs nonempty price series")
    start = min_entry_date or min(pts[0][0] for pts in series.values())
    end = end_date or max(pts[-1][0] for pts in series.values())
    blocks, validation, holdout = _periods(start,end)
    # Symbol split is by a fixed, seed-independent hash of symbol name, never
    # performance. Small universes explicitly report no independent symbol test.
    ranked_symbols = sorted(series, key=lambda s: (hashlib.sha256(("leaps-v3:"+s).encode()).hexdigest(),s))
    n_sealed = max(1, len(ranked_symbols)//4) if len(ranked_symbols)>=4 else 0
    sealed = ranked_symbols[:n_sealed]
    dev_symbols = ranked_symbols[n_sealed:]
    dev = {s:series[s] for s in dev_symbols}
    kw = dict(capital=config.total_capital,risk_penalty=risk_penalty,cost_bps=cost_bps)
    # The Evaluator truncates at end and does not create trades before start.
    # Explicit slicing prevents accidentally exposing future closes even if a
    # future code change modifies Evaluator internals.
    def make(data, bounds):
        a,b=bounds
        clipped={s:[(d,p) for d,p in pts if d<=b] for s,pts in data.items()}
        return Evaluator(clipped,start=a,end=b,**kw)

    train_e = [make(dev,b) for b in blocks]
    train_full = make(dev,(blocks[0][0],blocks[-1][1]))
    seed = config.seed if config.seed is not None else 7
    rng = random.Random(seed)
    space=CoarseSpace(param_ranges or LeapsParamRanges())
    archive={}
    cache={}
    snapshots=[]
    group_list=list(space.groups)
    rng.shuffle(group_list)
    fallback=space.enumerate()

    def train_score(ind):
        if ind.key in cache:
            return cache[ind.key]
        ms=[e.evaluate(ind) for e in train_e]
        full=train_full.evaluate(ind)
        scores=[_log_score(m,config.total_capital,(e.end-e.start).days/365.25,risk_penalty) for e,m in zip(train_e,ms)]
        worst_dd=max(m["max_drawdown_pct"] for m in [full,*ms])
        supported=full["trade_count"]>=_MIN_TRAIN_TRADES and all(m["trade_count"]>=1 for m in ms)
        risk_ok=worst_dd<=max_drawdown_limit
        raw=.5*median(scores)+.5*min(scores)
        fit=raw if supported and risk_ok else min(raw,0)-1-max(0,worst_dd-max_drawdown_limit)/100
        obj=dict(fitness=fit,train_score=raw,train_supported=supported,
                 max_drawdown_constraint_met=risk_ok,train_worst_drawdown=worst_dd,
                 train_blocks=[{**_window(e),**_public_metrics(m)} for e,m in zip(train_e,ms)])
        cache[ind.key]=(full,obj)
        return full,obj

    for ix in range(budget):
        group=group_list[ix%len(group_list)]
        candidate=None
        for _ in range(24):
            c=space.random(group,rng)
            if c.key not in archive:
                candidate=c
                break
        if candidate is None:
            candidate=next((c for c in fallback if c.key not in archive),None)
        if candidate is None:
            break
        full,info=train_score(candidate)
        archive[candidate.key]=(candidate,full,info)
        if (ix+1)%config.population_size==0 or ix+1==budget:
            vals=[r[2]["fitness"] for r in archive.values()]
            snapshots.append(dict(generation=len(snapshots)+1,best_fitness=max(vals),
                                  avg_fitness=sum(vals)/len(vals),worst_fitness=min(vals)))

    if archive and (not snapshots or len(archive)%config.population_size and len(snapshots)*config.population_size<len(archive)):
        vals=[r[2]["fitness"] for r in archive.values()]
        snapshots.append(dict(generation=len(snapshots)+1,best_fitness=max(vals),
                              avg_fitness=sum(vals)/len(vals),worst_fitness=min(vals)))
    candidates=sorted(archive.values(),key=lambda x:(-x[2]["fitness"],x[0].key))
    # Diagnostic-only reporting: count every training gate independently.
    # These values never participate in selection or trigger additional evaluations.
    def training_reasons(info):
        return [reason for reason, failed in (
            ("insufficient_trades", not info["train_supported"]),
            ("drawdown", not info["max_drawdown_constraint_met"]),
            ("nonpositive_score", info["train_score"]<=0),
        ) if failed]

    training_rejection_counts={key:sum(key in training_reasons(r[2]) for r in candidates)
                               for key in ("insufficient_trades","drawdown","nonpositive_score")}
    all_eligible=[r for r in candidates if not training_reasons(r[2])]
    eligible=all_eligible[:_SHORTLIST]
    stable=[]
    reviewed=[]
    for ind,full,info in eligible:
        ns=space.neighbors(ind)
        nm=[train_score(n)[1] for n in ns]
        fraction=sum(x["train_supported"] and x["max_drawdown_constraint_met"] and x["train_score"]>0 for x in nm)/len(nm) if nm else 0.
        med=median([x["train_score"] for x in nm]) if nm else 0.
        plateau=.5*info["train_score"]+.5*med
        row={**info,"fitness":plateau,"neighbor_count":len(nm),"neighbor_pass_fraction":fraction,
             "neighbor_median_score":med,"stable":fraction>=.6 and med>0}
        reviewed.append((ind,full,row))
        if row["stable"]:
            stable.append((ind,full,row))
    stable.sort(key=lambda x:(-x[2]["fitness"],x[0].key))
    # Validation only gates the pre-ranked training shortlist. Do not maximize
    # validation ROI, and do not look at holdout until selection is immutable.
    val_e=make(dev,validation)
    val_rows=[]
    rejection_counts={"insufficient_trades":0,"drawdown":0,"nonpositive_score":0}
    winner=None
    for ind,full,info in stable[:_VALIDATION_CAP]:
        vm=val_e.evaluate(ind)
        vscore=_log_score(vm,config.total_capital,(val_e.end-val_e.start).days/365.25,risk_penalty)
        passed=(vm["trade_count"]>=_MIN_VALIDATION_TRADES and vm["max_drawdown_pct"]<=max_drawdown_limit and vscore>0)
        if not passed:
            rejection_counts["insufficient_trades"]+=vm["trade_count"]<_MIN_VALIDATION_TRADES
            rejection_counts["drawdown"]+=vm["max_drawdown_pct"]>max_drawdown_limit
            rejection_counts["nonpositive_score"]+=vscore<=0
        row={**info,"validation":{**_window(val_e),**_public_metrics(vm),"score":vscore,"passed":passed}}
        val_rows.append((ind,full,row))
        if passed:
            winner=(ind,full,row)
            break

    def diagnostic_row(record):
        ind,full,info=record
        return {"key":ind.key, "params":ind.to_params_dict(), "training":_public_metrics(full),
                **info, "training_reasons":training_reasons(info)}

    # Show the nearest training candidates by number of failed gates, then
    # existing training fitness. This is a diagnostic ranking only, never a
    # substitute winner. The validation list is kept in actual gate order.
    nearest=sorted(candidates,key=lambda r:(len(training_reasons(r[2])),-r[2]["fitness"],r[0].key))[:5]
    best=None
    report=dict(status="no_qualified_candidate",holdout_evaluated=False,
                training_windows=[_window(e) for e in train_e],
                validation_window=_window(val_e),
                holdout_window={"start":holdout[0].isoformat(),"end":holdout[1].isoformat()},
                development_symbols=dev_symbols,sealed_symbols=sealed,
                training_eligible=len(eligible),training_gate_passed=len(all_eligible),
                training_rejection_counts=training_rejection_counts,
                training_diagnostics=[diagnostic_row(r) for r in nearest],
                neighborhood_diagnostics=[diagnostic_row(r) for r in reviewed],
                validation_diagnostics=[diagnostic_row(r) for r in val_rows],
                stable_candidates=len(stable),
                validation_reviewed=len(val_rows),validation_rejection_counts=rejection_counts,minimum_training_trades=_MIN_TRAIN_TRADES,
                minimum_validation_trades=_MIN_VALIDATION_TRADES)
    rows=[]
    if winner is not None:
        ind,full,info=winner
        # One selected winner, a disjoint forward window and a separately
        # unseen symbol cohort. Never use either return to change the selection.
        ho=make(dev,holdout).evaluate(ind,details=True)
        ho_pass=(ho["trade_count"]>=_MIN_VALIDATION_TRADES and ho["max_drawdown_pct"]<=max_drawdown_limit and
                 _log_score(ho,config.total_capital,(holdout[1]-holdout[0]).days/365.25,risk_penalty)>0)
        out_of_symbol=None
        if sealed:
            unseen=make({s:series[s] for s in sealed},holdout).evaluate(ind)
            unseen_pass=(unseen["trade_count"]>=_MIN_VALIDATION_TRADES and unseen["max_drawdown_pct"]<=max_drawdown_limit and
                         _log_score(unseen,config.total_capital,(holdout[1]-holdout[0]).days/365.25,risk_penalty)>0)
            out_of_symbol={**_public_metrics(unseen),"passed":unseen_pass}
        report.update(status="holdout_pass" if ho_pass and (out_of_symbol is None or out_of_symbol["passed"]) else "holdout_fail",
                      holdout_evaluated=True,holdout={**_public_metrics(ho),"nav_curve":ho["nav_curve"],"passed":ho_pass},
                      unseen_symbol_holdout=out_of_symbol)
        best={"rank":1,"key":ind.key,**ind.to_params_dict(),**train_full.evaluate(ind,details=True),**info}
        rows=[best]
    # No ranked holdout leaderboard. A failed selection reports diagnostics,
    # not a fallback fitted winner disguised as a validated strategy.
    return {
        "config":{**asdict(config),"engine_version":"v3","seed":seed,"budget":budget,"requested_budget":requested_budget,
                  "risk_penalty":risk_penalty,"cost_bps":cost_bps,"max_drawdown_limit":max_drawdown_limit,
                  "start":start.isoformat(),"end":end.isoformat()},
        "best":best,"final_population":rows,"snapshots":snapshots,"filtered_entries":[],
        "total_evaluated":len(archive),"v3_report":report,
        "diagnostics":{"training_evaluations_including_neighbors":len(cache),
                       "shortlist_reviewed":len(reviewed),"budget_exhausted":len(archive)<budget,
                       "method":"coarse_stratified_random_then_plateau_validation_gate"}
    }
