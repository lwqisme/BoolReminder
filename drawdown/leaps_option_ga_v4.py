"""V4 research replay. Selection sees past windows only. See docs/leaps-ga-v4-protocol.md."""
from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import date
from statistics import median
from time import perf_counter

from drawdown.leaps_ga_sessions import DAY, sessions
from drawdown.leaps_consistency import checkpoint, compact, select_fixed
from drawdown.leaps_option_ga import LeapsEvolutionConfig, LeapsIndividual, LeapsParamRanges
from drawdown.leaps_option_ga_v2 import Evaluator as BaseEvaluator, _CUTOFF, _FIELDS
from drawdown.leaps_option_ga_v3 import CoarseSpace

VERSION = "leaps-v4.0"
GUARDED_VERSION = "leaps-v4.1"
TREND_SESSIONS = 200
MAX_CANDIDATES = 450
MIN_DAYS, MIN_SESSIONS, WARMUP = 190, 120, 121
MIN_NEIGHBORS, PASS_FRACTION = 4, .60
MIN_TRAIN, MIN_WF, MIN_HOLDOUT = 6, 4, 2
SHORTLIST_SIZE = 5


def _digest(obj):
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _periods(start, end):
    days = (end - start).days + 1
    if not 8 <= days <= 365 * 30 + 1:
        raise ValueError("V4 需要至少 8 个日历日，最长 30 年。建议从 2018 年开始。")
    dev = 3 * days // 4
    edges = [start + (i * dev // 4) * DAY for i in range(5)] + [end + DAY]
    return [(a, b - DAY) for a, b in zip(edges, edges[1:])]


def _selection_periods(start, end):
    """Custom history stops at the user's cutoff. No reserved test is evaluated here."""
    days = (end - start).days + 1
    if not 8 <= days <= 365 * 30:
        raise ValueError("自选分界日前至少需要 8 个日历日，最长 30 年")
    edges = [start + (i * days // 4) * DAY for i in range(5)]
    return [(a, b - DAY) for a, b in zip(edges, edges[1:])]


def _split_symbols(symbols):
    ranked = sorted(symbols, key=lambda s: (hashlib.sha256(("leaps-v3:" + s).encode()).digest(), s))
    count = len(ranked) // 4
    return ranked[count:], ranked[:count]


def _pool(space, seed, budget):
    """Build the family graph once without prices. Even neighbor checks stay within budget."""
    rng = random.Random(seed)
    groups = list(space.groups)
    rng.shuffle(groups)
    positions = space.grids["position_pct"]
    candidates = {}
    fallback = space.enumerate()
    turn = 0
    # A separate stratum within each coverage round prevents a single mode
    # from getting all the large allocations when the two grid sizes share a divisor.
    while len(candidates) < budget:
        group = groups[turn % len(groups)]
        pos = positions[(turn % len(groups) + turn // len(groups)) % len(positions)]
        turn += 1
        for _ in range(16):
            values = [pos if name == "position_pct" else rng.choice(space.grids[name])
                      for name in _FIELDS]
            center = space.repair(group, values)
            if center.key not in candidates:
                break
        else:
            center = next((x for x in fallback if x.key not in candidates), None)
            if center is None:
                break
        candidates[center.key] = center
        neighbors = [x for x in space.neighbors(center) if x.key not in candidates]
        rng.shuffle(neighbors)
        first = next((x for x in neighbors if x.position_pct != center.position_pct), None)
        if first is not None:
            neighbors.remove(first)
            neighbors.insert(0, first)
        for x in neighbors[:min(5, budget - len(candidates))]:
            candidates[x.key] = x
    adjacency = {k: [n.key for n in space.neighbors(ind) if n.key in candidates and n.key != k]
                 for k, ind in candidates.items()}
    return candidates, adjacency


def _years(bounds):
    return max(1, (bounds[1] - bounds[0]).days) / 365.25


def _growth(metrics, capital, bounds):
    return math.log(max(metrics["final_equity"] / capital, 1e-12)) / _years(bounds)


def _weighted_terms(g, mid, dd, downside):
    # Single source for both the historical ranking and its visual explanation.
    return .75 * g + .25 * mid, -.5 * dd, -.25 * downside


def _score(full, blocks, capital, bounds):
    """All growth and risk terms are fractions, never percentage points."""
    active = [_growth(m, capital, b) for m, b in zip(blocks, bounds) if m["trade_count"]]
    g = _growth(full, capital, (bounds[0][0], bounds[-1][1]))
    dd = max(m["max_drawdown_pct"] for m in [full, *blocks]) / 100
    n = full["trade_count"]
    mid = median(active) if active else None
    downside = (math.sqrt(sum(min(x - mid, 0.) ** 2 for x in active) / len(active))
                if active else None)
    raw = None
    if active and n:
        growth, risk, dispersion = _weighted_terms(g, mid, dd, downside)
        raw = growth + risk + dispersion
    shrink = n / (n + 4) if raw is not None and raw > 0 else 1.
    return dict(g_full=g, g_med=mid, drawdown=dd, downside_dispersion=downside,
                active_windows=len(active), raw_score=raw, shrink=shrink,
                score=raw * shrink if raw is not None else None)


def _market_data(series, start, end, complete):
    if not series or len(series) > 25:
        raise ValueError("V4 需要 1 至 25 个标的")
    out = {}
    for symbol, points in sorted(series.items()):
        rows = [(d, float(p)) for d, p in points if start - 365 * DAY <= d <= min(end, complete)]
        if not rows or rows[-1][0] < start:
            raise ValueError(f"V4 缺少区间内已收盘行情，无法保留原分组 · {symbol}")
        if any(not math.isfinite(p) or p <= 0 for _, p in rows):
            raise ValueError(f"V4 收盘价无效 · {symbol}")
        if any(a[0] >= b[0] for a, b in zip(rows, rows[1:])):
            raise ValueError(f"V4 行情日期重复或无序 · {symbol}")
        out[symbol] = rows
    return out


def _coverage(data, bounds, complete, warmup_bars=WARMUP):
    """Use only session metadata for coverage. Each fold consults only its own prefix."""
    start, end = bounds[0][0], bounds[-1][1]
    expected = [set(sessions(a, min(b, complete))) for a, b in bounds]
    needed = sessions(start - 365 * DAY, start - DAY)[-warmup_bars:]
    all_dates = {s: {d for d, _ in pts} for s, pts in data.items()}
    symbols = {}
    for s, dates in all_dates.items():
        warmup = {d for d in dates if d < start}
        actual = sorted(d for d in dates if start <= d <= end)
        counts, missing, extra = [], [], []
        for b, want in zip(bounds, expected):
            seen = {d for d in dates if b[0] <= d <= b[1]}
            counts.append(len(seen))
            missing.append(len(want - seen))
            extra.append(len(seen - want))
        symbols[s] = dict(first_bar=min(dates).isoformat(), start=actual[0].isoformat(),
                          end=actual[-1].isoformat(), trading_days=len(actual),
                          warmup_days=len(warmup), warmup_ok=len(warmup) >= warmup_bars and set(needed) <= warmup,
                          by_window=counts, missing=missing, unexpected=extra)
    windows = []
    for i, (a, b) in enumerate(bounds):
        common = set.intersection(*all_dates.values()) & expected[i]
        windows.append(dict(name="W" + str(i + 1) if i < 4 else "H", start=a.isoformat(),
                            end=b.isoformat(), calendar_days=(b - a).days + 1,
                            expected_days=len(expected[i]), trading_days=len(common),
                            first_close=min(common).isoformat() if common else None,
                            last_close=max(common).isoformat() if common else None))
    return dict(symbols=symbols, windows=windows, completed_through=complete.isoformat(),
                requested_end_incomplete=end > complete,
                short_sample=any(w["calendar_days"] < 365 for w in windows[:4]))


def _coverage_reasons(coverage, names, indices):
    reasons = []
    rows = [coverage["symbols"][s] for s in names]
    if any(not x["warmup_ok"] for x in rows):
        reasons.append("warmup")
    if any(coverage["windows"][i]["calendar_days"] < MIN_DAYS or
           any(x["by_window"][i] < MIN_SESSIONS for x in rows) for i in indices):
        reasons.append("short_window")
    if any(x["missing"][i] or x["unexpected"][i] for x in rows for i in indices):
        reasons.append("incomplete_quotes")
    return reasons


def _benchmark(data, bounds, *, capital=None):
    """Buy equal-dollar slices once, not a daily rebalanced average of percent returns."""
    start, end = bounds
    updates = {}
    for symbol, points in data.items():
        first = None
        for day, close in points:
            if start <= day <= end:
                first = first or close
                updates.setdefault(day, {})[symbol] = close / first
        if first is None:
            return None
    marks = dict.fromkeys(data, 1.)
    peak, dd, curve = 1., 0., []
    for d in sorted(updates):
        marks.update(updates[d])
        value = sum(marks.values()) / len(marks)
        peak = max(peak, value)
        dd = max(dd, 1 - value / peak)
        if capital is not None:
            curve.append([d.isoformat(), round(value * capital, 2)])
    result = {"total_roi": round((value - 1) * 100, 2), "max_drawdown_pct": round(dd * 100, 2)}
    if capital is not None:
        result["nav_curve"] = curve
    return result


class Evaluator(BaseEvaluator):
    def detail(self, sym, t):
        # V2 rounds each ROI before display. Keep full precision until after
        # computing dollar P&L, and avoid building a price chart for every fill.
        return dict(symbol=sym, entry_date=t.entry.date.isoformat(), open_pct=t.open_pct,
                    unrealized_roi_pct=t.unrealized_roi_pct,
                    sell_events=[dict(date=s.date.isoformat(), pct_sold=s.pct_sold, roi_pct=s.roi_pct)
                                 for s in t.sell_events])


class GuardedEvaluator(Evaluator):
    """V4.1 changes admission only. V2 still owns sale plans, cash, costs and NAV."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.filters = {}
        self.schedules = {}
        self.next_closes = {}
        for s, pts in self.series.items():
            total = 0.
            for i, (d, price) in enumerate(pts):
                total += price
                if i >= TREND_SESSIONS:
                    total -= pts[i - TREND_SESSIONS][1]
                if i >= TREND_SESSIONS - 1 and price > total / TREND_SESSIONS and i + 1 < len(pts):
                    self.next_closes[s, d] = pts[i + 1]

    def evaluate(self, ind, *, details=False):
        # Evaluators are private to one window, and candidates run serially.
        self.cooldown = ind.cooldown_days
        return super().evaluate(ind, details=details)

    def entries(self, group):
        if group not in self.filters:
            delayed = []
            for symbol, signal in super().entries(group):
                execution = self.next_closes.get((symbol, signal.date))
                if execution:
                    d, p = execution
                    delayed.append((symbol, replace(signal, date=d, price=p)))
            self.filters[group] = sorted(delayed, key=lambda x: (x[1].date, -x[1].composite_score, x[0]))
        key = (group, self.cooldown)
        if key not in self.schedules:
            accepted = []
            for symbol, signal in self.filters[group]:
                d = signal.date
                if accepted and (d - accepted[-1][1].date).days <= self.cooldown:
                    continue
                reserved = [s for s, e in accepted[-2:] if (d - e.date).days < _CUTOFF]
                if len(reserved) < 2 and symbol not in reserved:
                    accepted.append((symbol, signal))
            self.schedules[key] = accepted
        return self.schedules[key]


def _activity(details, calendar, ind, capital, cost_bps):
    """Summarize actual purchases, not raw signals or the number of partial sales."""
    active = set()
    trades = []
    cost = cost_bps / 10000
    amount = capital * ind.position_pct / 100
    for t in details:
        sales = t["sell_events"]
        last = calendar[-1] if t["open_pct"] else sales[-1]["date"]
        active.update(d for d in calendar if t["entry_date"] <= d <= last)
        proceeds = sum(s["pct_sold"] / 100 * (1 + s["roi_pct"] / 100) * (1 - cost)
                       for s in sales)
        marked = t["open_pct"] / 100 * (1 + t["unrealized_roi_pct"] / 100)
        pnl = amount * ((proceeds + marked) / (1 + cost) - 1)
        trades.append(dict(symbol=t["symbol"], entry=t["entry_date"], end=last,
                           premium=round(amount, 2), open_pct=t["open_pct"], pnl=round(pnl, 2)))
    return dict(purchases=trades, active_days=len(active), trading_days=len(calendar))


def _simulate(data, interval, pool, capital, cost_bps, *, curve=False, guarded=False):
    """Explicit clipping protects the boundary even if Evaluator later changes."""
    a, b = interval
    clipped = {s: [(d, p) for d, p in pts if d <= b] for s, pts in data.items()}
    if not any(clipped.values()):
        empty = dict(total_roi=0., max_drawdown_pct=0., final_equity=capital,
                     cagr=0., trade_count=0, open_positions=0)
        return {key: dict(empty) for key in pool}
    engine_class = GuardedEvaluator if guarded else Evaluator
    engine = engine_class(clipped, start=a, end=b, capital=capital, cost_bps=cost_bps, risk_penalty=0.)
    results = {}
    for key, ind in pool.items():
        raw = engine.evaluate(ind, details=curve)
        result = {k: v for k, v in raw.items() if k not in {"fitness", "trade_details"}}
        if curve and "trade_details" in raw:
            calendar = sorted({d.isoformat() for pts in clipped.values() for d, _ in pts if a <= d})
            result["activity"] = _activity(raw["trade_details"], calendar, ind, capital, cost_bps)
        results[key] = result
    return results


@dataclass(frozen=True)
class ReplayRule:
    """A browser bookmark carries the strategy, never its past performance or market."""

    individual: LeapsIndividual
    algorithm_version: str
    cost_bps: float
    max_drawdown_limit: float

    @classmethod
    def parse(cls, rule):
        def number(value, low, high, *, positive=False):
            if (type(value) not in (int, float) or not low <= value <= high
                    or (positive and value <= 0)):
                raise ValueError("收藏参数不在允许范围内，请重新收藏")
            return value

        if not isinstance(rule, dict) or set(rule) != {
                "params", "algorithm_version", "cost_bps", "max_drawdown_limit"}:
            raise ValueError("收藏内容不完整，请重新收藏")
        version = rule["algorithm_version"]
        if version not in (VERSION, GUARDED_VERSION):
            raise ValueError("无法识别这组参数的版本")
        cost = number(rule["cost_bps"], 0, 500)
        limit = number(rule["max_drawdown_limit"], 0, 100, positive=True)
        p = rule["params"]
        if not isinstance(p, dict) or set(p) != {"drawdown_threshold_pct", "entry_mode", *_FIELDS}:
            raise ValueError("买卖参数不完整，请重新收藏")
        if p["entry_mode"] not in ("touch", "bounce", "both"):
            raise ValueError("无法识别买入条件")
        for key in ("stage1_days", "stage2_days", "cooldown_days"):
            if type(p[key]) is not int or not 0 <= p[key] <= 3650:
                raise ValueError("持有和冷却天数应为非负整数")
        for key in ("drawdown_threshold_pct", "position_pct", "stage1_sell", "stage2_sell"):
            number(p[key], 0, 100, positive=True)
        for key in ("stage1_profit", "stage2_profit"):
            number(p[key], 0, 10000)
        if p["stage1_days"] >= p["stage2_days"] or p["stage1_profit"] <= p["stage2_profit"]:
            raise ValueError("两档卖出条件的顺序无效")
        if version == GUARDED_VERSION and p["position_pct"] > min(10., limit / 4):
            raise ValueError("收藏的单笔仓位超出了 V4.1 限制")
        return cls(LeapsIndividual(**p), version, cost, limit)


def _check_group(rules):
    if not isinstance(rules, list) or not 1 <= len(rules) <= SHORTLIST_SIZE or not all(
            isinstance(r, ReplayRule) for r in rules):
        raise ValueError("请选择 1 至 5 组固定参数")
    if len({(r.algorithm_version, r.cost_bps, r.max_drawdown_limit) for r in rules}) != 1:
        raise ValueError("对比时仓位规则、成本和回撤筛选线须相同")
    if len({r.individual.key for r in rules}) != len(rules):
        raise ValueError("对比参数重复")


def parse_comparison_rules(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= SHORTLIST_SIZE:
        raise ValueError("请选择 1 至 5 组固定参数")
    rules = [ReplayRule.parse(r) for r in raw]
    _check_group(rules)
    return rules


def _calendar_runs(data, start, end, selected, capital, cost_bps, guarded):
    """Independent resets at calendar years and quarter starts. Neither view affects ranking."""
    years, rolling, cache = [], [], {}
    if not selected or end < start:
        return dict(years=years, rolling=rolling)
    needed = TREND_SESSIONS if guarded else WARMUP

    def observe(a, b):
        if (a, b) in cache:
            return cache[a, b]
        # Use exactly the same 365-day prehistory as a one-off bookmark replay.
        lookback = a - 365 * DAY
        window = {s: [(d, p) for d, p in pts if lookback <= d <= b] for s, pts in data.items()}
        expected = set(sessions(a, b))
        warm = set(sessions(lookback, a - DAY)[-needed:])
        dates = [{d for d, _ in pts} for pts in window.values()]
        problems = []
        if not expected or any({d for d in seen if d >= a} != expected for seen in dates):
            problems.append("incomplete_quotes")
        if any(not warm <= seen for seen in dates):
            problems.append("warmup")
        results = {} if problems else _simulate(window, (a, b), selected, capital, cost_bps, guarded=guarded)
        cache[a, b] = dict(start=a.isoformat(), end=b.isoformat(), issues=problems,
                           benchmark=None if problems else _benchmark(window, (a, b)),
                           results={k: compact(m) for k, m in results.items()})
        return cache[a, b]

    for year in range(start.year, end.year + 1):
        years.append(observe(max(start, date(year, 1, 1)), min(end, date(year, 12, 31))))
        for month in (1, 4, 7, 10):
            a, b = date(year, month, 1), date(year + 1, month, 1) - DAY
            if start <= a and b <= end:
                rolling.append(observe(a, b))
    return dict(years=years, rolling=rolling)


def _concentration(data, interval, selected, details, capital, cost_bps, guarded):
    """Describe filled orders, then re-run without the busiest symbol. Never score or re-rank."""
    result, batches = {}, {}
    for key, ind in selected.items():
        trades = details[key].get("activity", {}).get("purchases", [])
        if not trades:
            continue
        counts = Counter(t["symbol"] for t in trades)
        busiest = min(counts, key=lambda s: (-counts[s], s))
        result[key] = dict(symbol=busiest, count=counts[busiest], without=None)
        if len(data) > 1:
            batches.setdefault(busiest, {})[key] = ind
    for excluded, rules in batches.items():
        remaining = {s: pts for s, pts in data.items() if s != excluded}
        observed = _simulate(remaining, interval, rules, capital, cost_bps, guarded=guarded)
        for key, m in observed.items():
            result[key]["without"] = compact(m)
    return result


def compare_leaps_v4(series, rules, *, start, end, complete_through, capital, include_years=False):
    """Independent cash accounts on identical quotes. Keep input order, never pick a winner."""
    _check_group(rules)
    rule = rules[0]
    if type(capital) not in (int, float) or not 1 <= capital <= 1e12:
        raise ValueError("请输入有效的回放本金")
    if start.year < 1970 or end.year >= 9999 or not 0 <= (end - start).days <= 365 * 30:
        raise ValueError("请检查回放日期，区间最长 30 年")
    interval = (start, min(end, complete_through))
    if not sessions(*interval):
        raise ValueError("这段时间没有已收盘的美股交易日")
    guarded = rule.algorithm_version == GUARDED_VERSION
    data = _market_data(series, start, end, complete_through)
    coverage = _coverage(data, [interval], complete_through, TREND_SESSIONS if guarded else WARMUP)
    fixed = {r.individual.key: r.individual for r in rules}
    metrics = _simulate(data, interval, fixed, capital, rule.cost_bps, curve=True, guarded=guarded)
    out = dict(
        mode="compare", total_evaluated=len(fixed),
        config=dict(engine_version="v4", algorithm_version=rule.algorithm_version, guarded=guarded,
                    symbols=sorted(data), start=start.isoformat(), end=end.isoformat(),
                    total_capital=capital, cost_bps=rule.cost_bps,
                    max_drawdown_limit=rule.max_drawdown_limit),
        comparisons=[dict(key=k, params=ind.to_params_dict(), metrics=metrics[k]) for k, ind in fixed.items()],
        benchmark=_benchmark(data, interval, capital=capital),
        coverage=coverage["symbols"], completed_through=complete_through.isoformat(),
        data_hash=_digest(data),
    )
    if include_years:
        out.update(_calendar_runs(data, *interval, fixed, capital, rule.cost_bps, guarded))
    return out


def replay_leaps_v4(series, rule, *, start, end, complete_through, capital):
    """Single bookmark, preserving the original response fields."""
    out = compare_leaps_v4(series, [rule], start=start, end=end, complete_through=complete_through,
                          capital=capital)
    item = out.pop("comparisons")[0]
    out["benchmark"].pop("nav_curve", None)
    return dict(out, mode="replay", metrics=item["metrics"], params=item["params"])


def _rank_rows(pool, adjacency, full, blocks, bounds, capital, limit):
    """Only inputs available at the training boundary may affect this ranking."""
    counts = Counter()
    rows = {}
    for key, ind in pool.items():
        metrics = full[key]
        parts = [b[key] for b in blocks]
        terms = _score(metrics, parts, capital, bounds)
        score = terms["score"]
        worst = max(m["max_drawdown_pct"] for m in [metrics, *parts])
        failures = [code for code, bad in (
            ("insufficient_trades", metrics["trade_count"] < MIN_TRAIN or terms["active_windows"] < 2),
            ("drawdown", worst > limit),
            ("nonpositive_return", metrics["trade_count"] > 0 and metrics["total_roi"] <= 0),
            ("nonpositive_score", score is not None and score <= 0),
            ("no_score", score is None),
        ) if bad]
        counts.update(failures)
        if not metrics["trade_count"]:
            counts["no_trades"] += 1
        if metrics["total_roi"] > 0 and score is not None and score <= 0:
            counts["positive_return_nonpositive_score"] += 1
        rows[key] = dict(key=key, params=ind.to_params_dict(), training=metrics,
                         train_blocks=parts, components=terms, train_score=score,
                         train_worst_drawdown=worst, training_reasons=failures)
    for key, row in rows.items():
        neighbors = [rows[k] for k in adjacency[key]]
        scores = [n["train_score"] for n in neighbors if n["train_score"] is not None]
        mid = median(scores) if scores else None
        passing = sum(not n["training_reasons"] for n in neighbors)
        fraction = passing / len(neighbors) if neighbors else 0.
        enough = len(scores) >= MIN_NEIGHBORS
        eligible = not row["training_reasons"]
        stable = eligible and enough and fraction >= PASS_FRACTION and mid > 0
        plateau = (row["train_score"] + mid) / 2 if stable else None
        row.update(neighbor_count=len(neighbors), neighbor_scored=len(scores),
                   neighbor_pass_fraction=fraction, neighbor_passed=passing,
                   neighbor_median_score=mid, stable=stable, plateau_score=plateau)
        if eligible:
            counts["gate_passed"] += 1
            counts["stable" if stable else "isolated" if enough else "few_neighbors"] += 1

    def order(row):
        primary = row["plateau_score"] if row["stable"] else row["train_score"]
        return (not row["training"]["trade_count"], not row["stable"], len(row["training_reasons"]),
                -primary if primary is not None else math.inf,
                row["train_worst_drawdown"], row["key"])

    return rows, sorted(rows.values(), key=order), counts


def _fixed_screen(pool, graph, full, blocks, bounds, capital, limit, issues, ranking, benchmarks):
    """Prefix checks use only the original candidate order and relationships available at each size."""
    screen = select_fixed(ranking, benchmarks, issues, SHORTLIST_SIZE)
    checks = []
    keys = list(pool)
    for size in sorted({len(keys) // 3, 2 * len(keys) // 3} - {0, len(keys)}):
        prefix = {k: pool[k] for k in keys[:size]}
        partial = {k: [peer for peer in graph[k] if peer in prefix] for k in prefix}
        _, ordered, _ = _rank_rows(prefix, partial, full, blocks, bounds, capital, limit)
        checks.append(checkpoint(select_fixed(ordered, benchmarks, issues, SHORTLIST_SIZE)))
    screen["checks"] = checks + [checkpoint(screen)]
    return screen


def _train(pool, adjacency, full, blocks, bounds, capital, limit, coverage_issues, *,
           fixed=None, benchmarks=None):
    rows, ranking, counts = _rank_rows(pool, adjacency, full, blocks, bounds, capital, limit)
    if fixed is not None:
        fixed.update(_fixed_screen(pool, adjacency, full, blocks, bounds, capital, limit,
                                   coverage_issues, ranking, benchmarks))
    # Explanations are derived AFTER sorting and from these same, historical results only.
    active = [row for row in ranking if row["training"]["trade_count"]]
    for row in ranking[:SHORTLIST_SIZE]:
        m = row["training"]
        points = None
        if row["stable"]:
            c = row["components"]
            growth, risk, dispersion = _weighted_terms(
                c["g_full"], c["g_med"], c["drawdown"], c["downside_dispersion"])
            points = dict(growth=growth / 2, risk=risk / 2, dispersion=dispersion / 2,
                          trade_discount=(row["train_score"] - c["raw_score"]) / 2,
                          similar=row["neighbor_median_score"] / 2)
        row["evidence"] = dict(
            active=len(active), points=points,
            return_rank=1 + sum(p["training"]["total_roi"] > m["total_roi"] for p in active)
            if m["trade_count"] else None,
            risk_rank=1 + sum(p["train_worst_drawdown"] < row["train_worst_drawdown"] for p in active)
            if m["trade_count"] else None,
            profitable_windows=sum(b["total_roi"] > 0 and b["trade_count"] > 0 for b in row["train_blocks"]),
            variations=[dict(
                changed={k: v for k, v in other["params"].items() if row["params"][k] != v},
                total_roi=other["training"]["total_roi"], worst_dd=other["train_worst_drawdown"],
                trade_count=other["training"]["trade_count"], reasons=other["training_reasons"],
                score=other["train_score"])
                for other in (rows[k] for k in adjacency[row["key"]])],
        )
    reasons = list(coverage_issues)
    status = "insufficient" if reasons else "passed"
    if not counts["stable"]:
        if not counts["gate_passed"]:
            if counts["insufficient_trades"] == len(pool):
                reasons.append("insufficient_trades")
                status = "insufficient"
            else:
                reasons.append("training_failed")
                status = "insufficient" if coverage_issues else "failed"
        elif not counts["isolated"]:
            reasons.append("few_neighbors")
            status = "insufficient"
        else:
            reasons.append("no_plateau")
            status = "insufficient" if coverage_issues else "failed"
    names = ("insufficient_trades", "no_trades", "drawdown", "nonpositive_return", "nonpositive_score",
             "no_score", "positive_return_nonpositive_score", "gate_passed",
             "few_neighbors", "isolated", "stable")
    return dict(status=status, reasons=reasons, start=bounds[0][0].isoformat(),
                end=bounds[-1][1].isoformat(), evaluated=len(rows),
                enough_variations=sum(len(v) >= MIN_NEIGHBORS for v in adjacency.values()),
                counts={name: counts[name] for name in names},
                selected=ranking[0]["key"] if status == "passed" else None,
                diagnostics=ranking[:SHORTLIST_SIZE])


def _verdict(metrics, limit, min_trades, problems=(), *, require_profit=True):
    reasons = list(problems)
    if metrics["trade_count"] < min_trades:
        reasons.append("insufficient_trades")
    if metrics["max_drawdown_pct"] > limit:
        return "failed", [*reasons, "drawdown"]
    if reasons:
        return "insufficient", reasons
    if require_profit and metrics["total_roi"] <= 0:
        return "failed", ["nonpositive_return"]
    return "passed", []


def _walk_forward(folds, capital, limit):
    results = [f["test"] for f in folds if not f["diagnostic_only"]]
    n = sum(x["trade_count"] for x in results)
    active = sum(x["trade_count"] > 0 for x in results)
    worst = max(f["test"]["max_drawdown_pct"] for f in folds)
    # The returns are independent fresh-capital folds. Do not concatenate NAVs.
    eligible = all(f["training"]["selected"] for f in folds)
    log_sum = sum(math.log(max(x["final_equity"] / capital, 1e-12)) for x in results)
    reasons = list(dict.fromkeys(r for f in folds for r in f["reasons"]))
    if n < MIN_WF or active < 2:
        if "insufficient_trades" not in reasons:
            reasons.append("insufficient_trades")
    if any(f["status"] == "failed" for f in folds) or worst > limit:
        status = "failed"
    elif reasons:
        status = "insufficient"
    elif log_sum <= 0:
        status = "failed"
        reasons.append("nonpositive_return")
    else:
        status = "passed"
    return dict(status=status, reasons=reasons, trade_count=n, active_folds=active,
                observational_trades=sum(f["test"]["trade_count"] for f in folds if f["diagnostic_only"]),
                diagnostic_only=not eligible, worst_drawdown=worst,
                geometric_mean_roi=round(100 * math.expm1(log_sum / len(results)), 2)
                if eligible and active == len(folds) else None)


def evolve_leaps_parameters_v4(series, config=None, param_ranges=None, *,
                               min_entry_date=None, end_date=None, complete_through=None,
                               cost_bps=100., max_drawdown_limit=40., guarded=False,
                               shortlist_only=False, include_years=False):
    """Run one predeclared experiment. No preset, broker, file or global RNG writes."""
    started = perf_counter()
    config = config or LeapsEvolutionConfig()
    if config.capital_mode != "fixed":
        raise ValueError("V4 仅支持固定初始资金")
    if not 1 <= config.population_size <= 500 or not 1 <= config.generations <= 500:
        raise ValueError("V4 种群和代数须在 1 至 500 之间")
    if not math.isfinite(max_drawdown_limit) or not 0 < max_drawdown_limit <= 100:
        raise ValueError("回撤上限应大于 0 且不超过 100%")
    if not math.isfinite(cost_bps) or not 0 <= cost_bps <= 500:
        raise ValueError("单边成本应为 0 至 500 bps")
    capital = config.total_capital
    if not math.isfinite(capital) or not 1 <= capital <= 1e12:
        raise ValueError("V4 初始资金应为 1 至 10¹²")
    if not series or any(not pts for pts in series.values()):
        raise ValueError("V4 缺少标的行情，不能更改留出分组")
    start = min_entry_date or min(pts[0][0] for pts in series.values())
    end = end_date or max(pts[-1][0] for pts in series.values())
    if start.year < 1970 or end.year >= 9999:
        raise ValueError("V4 日期范围无效")
    periods = (_selection_periods if shortlist_only else _periods)(start, end)
    complete = complete_through or end
    if shortlist_only and end > complete:
        raise ValueError("选参截止日不能晚于最近已收盘交易日")
    data = _market_data(series, start, end, complete)
    development, sealed = (sorted(data), []) if shortlist_only else _split_symbols(data)
    dev = {s: data[s] for s in development}
    warmup = TREND_SESSIONS if guarded else WARMUP
    coverage = _coverage(data, periods, complete, warmup)
    seed = config.seed if config.seed is not None else 7
    requested = config.population_size * config.generations
    budget = min(requested, MAX_CANDIDATES)
    ranges = param_ranges or LeapsParamRanges()
    if guarded:
        low, high = ranges.position_pct
        cap = min(10., max_drawdown_limit / 4)
        if low > cap:
            raise ValueError(f"防守模式单笔上限为 {cap:g}%，请降低仓位下限或选择 V4.0 原始仓位")
        ranges = replace(ranges, position_pct=(low, min(high, cap)))
    pool, graph = _pool(CoarseSpace(ranges), seed, budget)
    cfg = dict(engine_version="v4", algorithm_version=GUARDED_VERSION if guarded else VERSION,
               guarded=guarded, capital_mode="fixed",
               total_capital=capital, seed=seed, budget=budget, requested_budget=requested,
               population_size=config.population_size, generations=config.generations,
               start=start.isoformat(), end=end.isoformat(), cost_bps=cost_bps,
               max_drawdown_limit=max_drawdown_limit, param_ranges=asdict(ranges),
               symbols=sorted(data))
    bench = {"cash": {"total_roi": 0., "max_drawdown_pct": 0.}}
    blocks, folds = [], []
    detail_count = 0
    screens = {}

    def package(report):
        # Only the original four development windows. Never unlock or rank the final period.
        snapshots, later = [], {}
        for label, screen in screens.items():
            chosen = {row["key"]: pool[row["key"]] for row in screen["diagnostics"]}
            cutoff = periods[screen["used"] - 1][1]
            if include_years:
                screen.update(_calendar_runs(dev, start, cutoff, chosen, capital, cost_bps, guarded))
                if label == "early":
                    # Keep the frozen screen independent of any return after its decision date.
                    later = _calendar_runs(dev, cutoff + DAY, periods[3][1], chosen,
                                           capital, cost_bps, guarded)
        show = {row["key"] for screen in screens.values() for row in screen["diagnostics"]}
        for i, metrics in enumerate(blocks):
            a, b = periods[i]
            snapshots.append(dict(start=a.isoformat(), end=b.isoformat(), benchmark=bench[f"W{i+1}"],
                                  issues=_coverage_reasons(coverage, development, [i]),
                                  results={k: compact(metrics[k]) for k in sorted(show)}))
        report["fixed"] = dict(screens=screens, periods=snapshots, later=later)
        calendar_count = 0
        for s in (*screens.values(), later):
            unique = {(p["start"], p["end"]): p for name in ("years", "rolling") for p in s.get(name, ())}
            calendar_count += sum(len(p["results"]) for p in unique.values())
        report.update(
            development_symbols=development, sealed_symbols=sealed, coverage=coverage,
            benchmarks=bench, folds=folds, config_hash=_digest(cfg), data_hash=_digest(data),
            pool_hash=_digest(list(pool)),
            limits=dict(min_train=MIN_TRAIN, min_wf=MIN_WF, min_holdout=MIN_HOLDOUT,
                        min_neighbors=MIN_NEIGHBORS, neighbor_fraction=PASS_FRACTION,
                        min_days=MIN_DAYS, min_sessions=MIN_SESSIONS, warmup=warmup))
        # Never surface a research candidate through the legacy live-preset fields.
        return dict(config=cfg, v4_report=report, total_evaluated=len(pool), best=None,
                    final_population=[], snapshots=[], filtered_entries=[],
                    diagnostics=dict(training_simulations=len(pool) * (5 if shortlist_only else 7),
                                     training_detail_replays=detail_count, fold_tests=len(folds),
                                     comparison_tests=sum(len(f["alternatives"]) for f in folds),
                                     holdout_tests=int(bool(report.get("holdout"))) +
                                     int(bool(report.get("unseen_symbol_holdout"))),
                                     calendar_simulations=calendar_count,
                                     concentration_simulations=sum(
                                         bool(row.get("concentration", {}).get("without"))
                                         for s in screens.values() for row in s["diagnostics"]),
                                     elapsed_ms=round((perf_counter() - started) * 1000, 2)))

    # A test window is only promoted to training data in the NEXT fold.
    def train(k):
        nonlocal detail_count
        while len(blocks) < k:
            i = len(blocks)
            blocks.append(_simulate(dev, periods[i], pool, capital, cost_bps, guarded=guarded))
            bench[f"W{i + 1}"] = _benchmark(dev, periods[i])
        interval = (start, periods[k - 1][1])
        full = _simulate(dev, interval, pool, capital, cost_bps, guarded=guarded)
        screen = screens.setdefault("early" if k == 2 else "all", {}) if k in (2, 4) else None
        report = _train(pool, graph, full, blocks, periods[:k], capital, max_drawdown_limit,
                        _coverage_reasons(coverage, development, range(k)), fixed=screen,
                        benchmarks=[bench[f"W{i+1}"] for i in range(k)])
        report["benchmark"] = _benchmark(dev, interval, capital=capital)
        # Rank first. Only then build the historical charts for this frozen list.
        picks = {row["key"]: pool[row["key"]] for row in report["diagnostics"]}
        fixed_rows = screen["diagnostics"] if screen is not None and include_years else []
        selected = {row["key"]: pool[row["key"]] for row in fixed_rows}
        picks.update(selected)
        details = _simulate(dev, interval, picks, capital, cost_bps, curve=True, guarded=guarded)
        detail_count += len(picks)
        checks = _concentration(dev, interval, selected, details, capital, cost_bps, guarded)
        for row in fixed_rows:
            key = row["key"]
            if key in checks:
                row["concentration"] = checks[key]
                row["training"]["activity"] = details[key]["activity"]
        for row in report["diagnostics"]:
            replay = details[row["key"]]
            for field in ("nav_curve", "activity"):
                if field in replay:
                    row["training"][field] = replay[field]
        return report

    if shortlist_only:
        # In the two-request manual experiment even the price request ends at the cutoff.
        cfg["mode"] = "shortlist"
        return dict(package(dict(status="unverified", training=train(4), frozen=None,
                                 holdout_evaluated=False)), mode="shortlist")

    for k in (2, 3):
        training = train(k)
        # When no candidate qualifies, observe the pre-ranked train diagnostic
        # on the next development window. It cannot qualify or open the holdout.
        key = training["selected"] or training["diagnostics"][0]["key"]
        # All displayed candidates use the same next period. Only the original first
        # choice can affect the verdict or unlock the one-candidate final holdout.
        fixed = {row["key"]: pool[row["key"]] for row in training["diagnostics"]}
        observed = _simulate(dev, periods[k], fixed, capital, cost_bps, curve=True, guarded=guarded)
        test = observed.pop(key)
        issues = _coverage_reasons(coverage, development, [k])
        status, reasons = _verdict(test, max_drawdown_limit, 1, issues, require_profit=False)
        if not training["selected"]:
            reasons = list(dict.fromkeys(training["reasons"] + reasons))
            status = "failed" if "failed" in (training["status"], status) else "insufficient"
        folds.append(dict(fold=k - 1, training=training, key=key, test=test, test_window=f"W{k + 1}",
                          status=status, reasons=reasons, diagnostic_only=not training["selected"],
                          alternatives=observed, benchmark=_benchmark(dev, periods[k], capital=capital)))
    wf = _walk_forward(folds, capital, max_drawdown_limit)
    final = train(4)
    final["activity"] = final["diagnostics"][0]["training"].get("activity")
    frozen = None
    holdout = unseen = None
    status, reasons = wf["status"], wf["reasons"].copy()
    if status != "passed":
        skip = "wf_gate"
    elif final["status"] != "passed":
        status, reasons, skip = final["status"], final["reasons"].copy(), "retrain_gate"
    else:
        skip = None
        key = final["selected"]
        frozen = dict(key=key, params=pool[key].to_params_dict())

        def test_frozen(names):
            cohort = {s: data[s] for s in names}
            metrics = _simulate(cohort, periods[4], {key: pool[key]}, capital, cost_bps,
                                curve=True, guarded=guarded)[key]
            problems = _coverage_reasons(coverage, names, [4])
            verdict, why = _verdict(metrics, max_drawdown_limit, MIN_HOLDOUT, problems)
            return dict(key=key, symbols=names, status=verdict, reasons=why,
                        benchmark=_benchmark(cohort, periods[4], capital=capital), **metrics)

        holdout = test_frozen(development)
        unseen = test_frozen(sealed) if sealed else None
        tests = [holdout] + ([unseen] if unseen else [])
        reasons = list(dict.fromkeys(r for x in tests for r in x["reasons"]))
        if not sealed:
            reasons.append("no_sealed_symbols")
        if any(x["status"] == "failed" for x in tests):
            status = "failed"
        elif reasons:
            status = "insufficient"
        else:
            status = "passed"

    return package(dict(status=status, reasons=reasons, walk_forward=wf, training=final,
                        frozen=frozen, holdout_evaluated=holdout is not None, holdout=holdout,
                        unseen_symbol_holdout=unseen, skip_reason=skip))
