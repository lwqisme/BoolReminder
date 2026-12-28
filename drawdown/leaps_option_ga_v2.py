"""LEAPS GA V2: isolated research engine. No changes to live signal generation.

The same entry indicator and Black-Scholes proxy as V1; fixed initial-dollar
allocation, explicit close/mark prices, daily NAV, and a seeded island search.
All caches belong to one evaluation dataset, never to the global process.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict, OrderedDict
from dataclasses import asdict
from datetime import date, timedelta
from itertools import product
import math
import random

from drawdown.leaps_option_ga import (
    LeapsEvolutionConfig, LeapsIndividual, LeapsParamRanges, LeapsEntrySignal,
    LeapsSellEvent, LeapsTrade, _dd_options, _ENTRY_MODE_OPTIONS,
    detect_leaps_entries, proxy_option_roi, bollinger_lower_band,
)

_FIELDS = (
    "stage1_days", "stage1_profit", "stage1_sell", "stage2_days",
    "stage2_profit", "stage2_sell", "position_pct", "cooldown_days",
)
_DAY_FIELDS = {"stage1_days", "stage2_days", "cooldown_days"}
_CUTOFF = 130
_EXPIRATION = 190


class SearchSpace:
    """Finite lattice with explicit valid ordered pairs; no rejection deadlocks."""

    def __init__(self, ranges: LeapsParamRanges):
        self.grids = {}
        for name in ("drawdown_threshold_pct", *_FIELDS):
            lo, hi = getattr(ranges, name)
            if not all(math.isfinite(x) for x in (lo, hi)) or lo > hi:
                raise ValueError(f"V2 invalid range: {name}")
            if name in _DAY_FIELDS and (lo < 0 or hi > 3650):
                raise ValueError(f"V2 invalid days: {name}")
            if name in {"stage1_sell", "stage2_sell", "position_pct", "drawdown_threshold_pct"} and not (0 < lo <= hi <= 100):
                raise ValueError(f"V2 invalid percentage: {name}")
            if name in {"stage1_profit", "stage2_profit"} and (lo < 0 or hi > 10000):
                raise ValueError(f"V2 invalid profit: {name}")
            if name == "drawdown_threshold_pct":
                values = _dd_options(ranges)
                values = sorted(set([x for x in values if lo <= x <= hi] + [lo]))
            elif name in _DAY_FIELDS:
                values = list(range(math.ceil(lo), math.floor(hi) + 1))
            else:
                scale = 10 if name == "position_pct" else 1
                values = sorted(set([lo, hi] + [i / scale for i in range(math.ceil(lo * scale), math.floor(hi * scale) + 1)]))
            if not values:
                raise ValueError(f"V2 empty range: {name}")
            self.grids[name] = values
        self.groups = list(product(self.grids["drawdown_threshold_pct"], _ENTRY_MODE_OPTIONS))
        # Use sorted grids and binary search instead of allocating Cartesian
        # products of potentially wide custom profit ranges.
        self.days1 = [x for x in self.grids["stage1_days"] if x < self.grids["stage2_days"][-1]]
        self.profits1 = [x for x in self.grids["stage1_profit"] if x > self.grids["stage2_profit"][0]]
        if not self.days1 or not self.profits1:
            raise ValueError("V2 requires S1 days < S2 days and S1 profit > S2 profit")

    @staticmethod
    def _nearest(values, target):
        i = bisect_left(values, target)
        if i == len(values):
            return values[-1]
        if i == 0:
            return values[0]
        return min((values[i - 1], values[i]), key=lambda x: abs(x - target))

    def repair(self, group, values):
        v = dict(zip(_FIELDS, values))
        v["stage1_days"] = self._nearest(self.days1, v["stage1_days"])
        d2 = self.grids["stage2_days"]
        v["stage2_days"] = self._nearest(d2[bisect_right(d2, v["stage1_days"]):], v["stage2_days"])
        v["stage1_profit"] = self._nearest(self.profits1, v["stage1_profit"])
        p2 = self.grids["stage2_profit"]
        v["stage2_profit"] = self._nearest(p2[:bisect_left(p2, v["stage1_profit"])], v["stage2_profit"])
        return LeapsIndividual(group[0], group[1], **v)

    def random(self, group, rng):
        return self.repair(group, [rng.choice(self.grids[name]) for name in _FIELDS])

    def breed(self, group, a, b, rng, config):
        values = []
        for name in _FIELDS:
            x = getattr(a, name)
            if rng.random() < config.crossover_rate and rng.random() < .5:
                x = getattr(b, name)
            grid = self.grids[name]
            if rng.random() < config.mutation_rate:
                if rng.random() < .2:
                    x = rng.choice(grid)
                else:
                    index = bisect_left(grid, x)
                    step = max(1, round(len(grid) * .1))
                    x = grid[max(0, min(len(grid) - 1, index + rng.randint(-step, step)))]
            values.append(x)
        return self.repair(group, values)

    def enumerate(self):
        for group in self.groups:
            for d1 in self.days1:
                days2 = self.grids["stage2_days"]
                for d2 in days2[bisect_right(days2, d1):]:
                    for p1 in self.profits1:
                        profits2 = self.grids["stage2_profit"]
                        for p2 in profits2[:bisect_left(profits2, p1)]:
                            for s1, s2, pos, cd in product(*(self.grids[n] for n in
                                    ("stage1_sell", "stage2_sell", "position_pct", "cooldown_days"))):
                                yield LeapsIndividual(group[0], group[1], d1, p1, s1,
                                                      d2, p2, s2, pos, cd)


class Evaluator:
    """Fixed-capital close-to-close simulation and cached candidate evaluation."""

    def __init__(self, series, *, start=None, end=None, capital=10000.0,
                 risk_penalty=1.0, cost_bps=0.0):
        if not math.isfinite(capital) or capital <= 0:
            raise ValueError("V2 capital must be positive")
        if not math.isfinite(risk_penalty) or not 0 <= risk_penalty <= 10:
            raise ValueError("V2 risk penalty must be between 0 and 10")
        if not math.isfinite(cost_bps) or not 0 <= cost_bps <= 500:
            raise ValueError("V2 cost must be between 0 and 500 bps")
        self.end = end or max((d for pts in series.values() for d, _ in pts), default=date.min)
        self.series = {}
        for sym, pts in sorted(series.items()):
            pts = [(d, float(p)) for d, p in pts if d <= self.end]
            if any(not math.isfinite(p) or p <= 0 for _, p in pts):
                raise ValueError(f"V2 invalid close: {sym}")
            if any(a[0] >= b[0] for a, b in zip(pts, pts[1:])):
                raise ValueError(f"V2 dates must be strictly increasing: {sym}")
            if pts:
                self.series[sym] = pts
        if not self.series:
            raise ValueError("V2 needs nonempty price data")
        self.start = start or min(pts[0][0] for pts in self.series.values())
        if self.start > self.end:
            raise ValueError("V2 start must not exceed end")
        self.dates = sorted({self.start, self.end} | {d for pts in self.series.values() for d, _ in pts if self.start <= d <= self.end})
        self.series_dates = {s: [d for d, _ in pts] for s, pts in self.series.items()}
        self.capital, self.risk_penalty, self.cost = capital, risk_penalty, cost_bps / 10000
        self.entry_cache = {}
        self.paths = {}
        self.plans = OrderedDict()
        self.metrics = {}
        self.bbands = {}
        self.cache_hits = 0

    def entries(self, group):
        if group not in self.entry_cache:
            entries = []
            for sym, pts in self.series.items():
                entries.extend((sym, e) for e in detect_leaps_entries(
                    pts, group[0], group[1], min_entry_date=self.start))
            self.entry_cache[group] = sorted(entries, key=lambda se: (se[1].date, -se[1].composite_score, se[0]))
        return self.entry_cache[group]

    def path(self, sym, e):
        key = (sym, e.date)
        if key not in self.paths:
            dates = self.series_dates[sym]
            i = bisect_right(dates, e.date)
            cutoff = e.date + timedelta(days=_CUTOFF)
            cutoff_index = bisect_left(dates, cutoff)
            stop = min(len(dates), cutoff_index + 1)
            expiration = e.date + timedelta(days=_EXPIRATION)
            rows = [(e.date, e.price, 0.0)]
            for d, p in self.series[sym][i:stop]:
                rows.append((d, p, proxy_option_roi(e.price, p, e.date, d, expiration, e.price * 1.10)))
            self.paths[key] = (tuple(rows), tuple(row[0] for row in rows), cutoff_index < len(dates))
        return self.paths[key]

    def plan(self, sym, e, ind):
        stages = tuple(ind.to_stages())
        key = (sym, e.date, stages)
        if key in self.plans:
            self.plans.move_to_end(key)
            return self.plans[key]
        rows, _, _ = self.path(sym, e)
        rem, triggered, sells, expired = 100.0, set(), [], False
        for d, price, roi in rows[1:]:
            hold = (d - e.date).days
            if hold >= _CUTOFF:
                sells.append(LeapsSellEvent(d, price, rem, roi))
                rem, expired = 0.0, True
                break
            for ix, (min_days, profit, fraction) in enumerate(stages):
                if ix not in triggered and hold >= min_days and roi >= profit:
                    sold = min(rem, fraction)
                    sells.append(LeapsSellEvent(d, price, sold, roi))
                    rem -= sold
                    triggered.add(ix)
                    if rem <= 1e-9:
                        break
            if rem <= 1e-9:
                break
        # Unsold positions remain open at the common sample end; never invent
        # a cutoff trade or filter candidates by their own minimum hold period.
        mark = rows[-1][2] if rem > 1e-9 else 0.0
        total = sum(s.pct_sold * s.roi_pct / 100 for s in sells) + rem * mark / 100
        trade = LeapsTrade(e, tuple(sells), expired, total, rem, mark)
        self.plans[key] = trade
        if len(self.plans) > 20000:
            self.plans.popitem(last=False)
        return trade

    def evaluate(self, ind, *, details=False):
        key = ind.key
        if not details and key in self.metrics:
            self.cache_hits += 1
            return self.metrics[key]
        candidates = defaultdict(list)
        for sym, entry in self.entries((ind.drawdown_threshold_pct, ind.entry_mode)):
            candidates[entry.date].append((sym, entry))
        cash, peak, mdd = self.capital, self.capital, 0.0
        amount = self.capital * ind.position_pct / 100
        open_positions, executed, sales = {}, [], defaultdict(list)
        next_entry = None
        nav_curve = []
        for d in self.dates:
            # Sales first; proceeds may finance a new purchase on the same close.
            for pos_id, sale in sales.pop(d, []):
                pos = open_positions[pos_id]
                fraction = sale.pct_sold / 100
                cash += pos["basis"] * fraction * (1 + sale.roi_pct / 100) * (1 - self.cost)
                pos["remaining"] -= fraction
                if pos["remaining"] <= 1e-9:
                    del open_positions[pos_id]
            for sym, e in candidates.get(d, ()):
                # Retain V1's one entry per date and global cooldown convention.
                if next_entry is not None and d <= next_entry:
                    break
                if cash + 1e-9 < amount:
                    break
                trade = self.plan(sym, e, ind)
                basis = amount / (1 + self.cost)
                cash -= amount
                pos_id = len(executed)
                executed.append((sym, trade))
                open_positions[pos_id] = {"sym": sym, "entry": e, "basis": basis, "remaining": 1.0}
                for sale in trade.sell_events:
                    sales[sale.date].append((pos_id, sale))
                next_entry = d + timedelta(days=ind.cooldown_days)
            net = cash
            for pos in open_positions.values():
                rows, dates, _ = self.path(pos["sym"], pos["entry"])
                ix = bisect_right(dates, d) - 1
                net += pos["basis"] * pos["remaining"] * (1 + rows[ix][2] / 100)
            peak = max(peak, net)
            mdd = max(mdd, (peak - net) / peak)
            if details:
                nav_curve.append([d.isoformat(), round(net, 2)])
        years = (self.end - self.start).days / 365.0
        ratio = net / self.capital
        try:
            cagr = (ratio ** (1 / years) - 1) * 100 if years > 0 and ratio >= 0 else 0.0
            cagr = round(cagr, 2) if math.isfinite(cagr) else None
        except OverflowError:
            cagr = None
        metrics = {
            "fitness": ratio * math.exp(-self.risk_penalty * mdd),
            "total_roi": round((ratio - 1) * 100, 2),
            "final_equity": round(net, 2), "cagr": cagr,
            "max_drawdown_pct": round(mdd * 100, 2), "trade_count": len(executed),
            "open_positions": len(open_positions),
        }
        self.metrics[key] = metrics
        if not details:
            return metrics
        return {**metrics, "trade_details": [self.detail(s, t) for s, t in executed], "nav_curve": nav_curve}

    def detail(self, sym, t):
        if sym not in self.bbands:
            self.bbands[sym] = dict(bollinger_lower_band(self.series[sym]))
        end = max([t.entry.date, *(s.date for s in t.sell_events)])
        if t.open_pct > 0:
            end = min(self.end, self.series_dates[sym][-1])
        start = t.entry.date - timedelta(days=60)
        end += timedelta(days=30)
        result = {**asdict(t.entry), "symbol": sym, "entry_date": t.entry.date.isoformat(),
                  "entry_price": t.entry.price, "total_roi_pct": round(t.total_roi_pct, 2),
                  "expired": t.expired, "open_pct": round(t.open_pct, 2),
                  "unrealized_roi_pct": round(t.unrealized_roi_pct, 2)}
        result.pop("date")
        result.pop("price")
        result["sell_events"] = [{**asdict(s), "date": s.date.isoformat(),
                                 "roi_pct": round(s.roi_pct, 2)} for s in t.sell_events]
        result["price_series"] = [{"date": d.isoformat(), "price": p, "bollinger_lower": self.bbands[sym][d]}
                                  for d, p in self.series[sym] if start <= d <= end]
        return result


def evolve_leaps_parameters_v2(series, config=None, param_ranges=None, *,
                               min_entry_date=None, end_date=None, risk_penalty=1.0,
                               cost_bps=0.0, search="islands", robust_folds=1, max_drawdown_limit=None):
    """Search under an exact unique-evaluation cap; random baseline shares evaluator."""
    config = config or LeapsEvolutionConfig()
    if config.capital_mode != "fixed":
        raise ValueError("LEAPS GA V2 only supports fixed capital")
    if not 1 <= config.population_size <= 500 or not 1 <= config.generations <= 500:
        raise ValueError("V2 population/generations out of range")
    budget = config.population_size * config.generations
    if budget > 10000:
        raise ValueError("V2 evaluation budget may not exceed 10000")
    if not 0 <= config.mutation_rate <= 1 or not 0 <= config.crossover_rate <= 1:
        raise ValueError("V2 rates must be between 0 and 1")
    if search not in {"islands", "random"}:
        raise ValueError("unknown V2 search")
    seed = config.seed if config.seed is not None else random.SystemRandom().randrange(2**32)
    rng = random.Random(seed)
    space = SearchSpace(param_ranges or LeapsParamRanges())
    evaluator = Evaluator(series, start=min_entry_date, end=end_date,
                          capital=config.total_capital, risk_penalty=risk_penalty, cost_bps=cost_bps)
    if max_drawdown_limit is not None and (not math.isfinite(max_drawdown_limit) or not 0 < max_drawdown_limit <= 100):
        raise ValueError("V2 max drawdown limit must be in (0, 100]")
    if not isinstance(robust_folds, int) or not 1 <= robust_folds <= 6:
        raise ValueError("V2 robust_folds must be an integer between 1 and 6")
    days = (evaluator.end - evaluator.start).days + 1
    # Do not create meaningless short folds for narrow user-selected dates.
    fold_count = min(robust_folds, max(1, days // _CUTOFF))
    folds = []
    if fold_count > 1:
        for i in range(fold_count):
            a = evaluator.start + timedelta(days=days * i // fold_count)
            b = evaluator.start + timedelta(days=days * (i + 1) // fold_count - 1)
            folds.append(Evaluator(series, start=a, end=b, capital=config.total_capital,
                                   risk_penalty=risk_penalty, cost_bps=cost_bps))

    def score(ind):
        metrics = evaluator.evaluate(ind)
        fm = [fold.evaluate(ind) for fold in folds]
        if fm:
            logs = [math.log(max(m["fitness"], 1e-12)) for m in fm]
            # Mean + worst fold, with zero trades reported rather than invented
            # returns. Equal chronological blocks, fresh cash and common horizons.
            robust = math.exp(.5 * sum(logs) / len(logs) + .5 * min(logs))
            metrics = {**metrics, "single_window_fitness": metrics["fitness"], "fitness": robust,
                       "fold_metrics": fm}
        worst_dd = max(m["max_drawdown_pct"] for m in [metrics, *fm])
        if max_drawdown_limit is not None:
            violation = max(0., worst_dd - max_drawdown_limit)
            metrics = {**metrics, "unconstrained_fitness": metrics["fitness"],
                       "max_drawdown_constraint_met": violation == 0.,
                       "fitness": -violation if violation else metrics["fitness"]}
        return metrics

    groups = list(space.groups)
    rng.shuffle(groups)
    islands = defaultdict(list)
    archive = {}
    snapshots, fallback = [], space.enumerate()
    best = None
    for i in range(budget):
        # First half evenly explores entry-rule islands. Later, retain a 25%
        # exploration quota while allocating the rest to the stronger groups.
        if search == "random" or i < max(len(groups), budget // 2) or rng.random() < .25:
            group = groups[i % len(groups)]
        else:
            group = max(rng.sample(groups, min(4, len(groups))),
                        key=lambda g: islands[g][0][0] if islands[g] else -math.inf)
        pool = islands[group]
        child = None
        for _ in range(24):
            if search == "random" or len(pool) < 2 or rng.random() < .2:
                candidate = space.random(group, rng)
            else:
                def parent():
                    return max(rng.sample(pool, min(max(1, config.tournament_size), len(pool))), key=lambda p: p[0])[1]
                candidate = space.breed(group, parent(), parent(), rng, config)
            if candidate.key not in archive:
                child = candidate
                break
        if child is None:
            child = next((x for x in fallback if x.key not in archive), None)
            if child is None:
                break
            group = (child.drawdown_threshold_pct, child.entry_mode)
            pool = islands[group]
        metrics = score(child)
        fit = metrics["fitness"]
        archive[child.key] = (child, metrics)
        pool.append((fit, child))
        pool.sort(key=lambda p: (-p[0], p[1].key))
        del pool[max(4, config.elitism_count * 2):]
        if best is None or fit > best[1]["fitness"] or (fit == best[1]["fitness"] and child.key < best[0].key):
            best = (child, metrics)
        if (i + 1) % config.population_size == 0 or i + 1 == budget:
            batch = list(archive.values())[-config.population_size:]
            fits = [m["fitness"] for _, m in batch]
            snapshots.append({"generation": len(snapshots) + 1, "best_fitness": best[1]["fitness"],
                              "avg_fitness": sum(fits) / len(fits), "worst_fitness": min(fits),
                              "best_key": best[0].key, "best_params": best[0].to_params_dict()})
    if archive and len(archive) % config.population_size and len(snapshots) * config.population_size < len(archive):
        fits = [m["fitness"] for _, m in list(archive.values())[-(len(archive) % config.population_size):]]
        snapshots.append({"generation": len(snapshots) + 1, "best_fitness": best[1]["fitness"],
                          "avg_fitness": sum(fits) / len(fits), "worst_fitness": min(fits),
                          "best_key": best[0].key, "best_params": best[0].to_params_dict()})
    ranked = sorted(archive.values(), key=lambda x: (-x[1]["fitness"], x[0].key))
    rows = []
    for n, (ind, metrics) in enumerate(ranked, 1):
        if n <= 10:
            metrics = {**evaluator.evaluate(ind, details=True), **metrics}
        rows.append({"rank": n, "key": ind.key, **ind.to_params_dict(), **metrics})
    return {
        "config": {**asdict(config), "seed": seed, "engine_version": "v2", "search": search,
                   "risk_penalty": risk_penalty, "cost_bps": cost_bps,
                   "robust_folds": fold_count, "max_drawdown_limit": max_drawdown_limit, "budget": budget, "start": evaluator.start.isoformat(), "end": evaluator.end.isoformat()},
        "snapshots": snapshots, "best": rows[0] if rows else None, "final_population": rows,
        "filtered_entries": [], "total_evaluated": len(rows),
        "diagnostics": {"entry_groups": len(evaluator.entry_cache), "cached_paths": len(evaluator.paths),
                        "cached_plans": len(evaluator.plans), "exhausted": len(rows) < budget},
    }
