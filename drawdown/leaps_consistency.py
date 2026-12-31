"""Secondary, training-only ranking by period consistency. No holdout data or re-selection."""
from __future__ import annotations


def compact(metrics):
    return {name: metrics[name] for name in ("total_roi", "max_drawdown_pct", "trade_count")}


def _selection(row, benchmarks):
    parts = row["train_blocks"]
    active = [m for m in parts if m["trade_count"] > 0]
    profits = sum(m["total_roi"] > 0 for m in active)
    wins = sum(m["trade_count"] > 0 and m["total_roi"] > 0 and m["total_roi"] > b["total_roi"]
               for m, b in zip(parts, benchmarks, strict=True))
    return dict(profits=profits, wins=wins, active=len(active),
                worst=min(m["total_roi"] for m in active))


def _order(item):
    row, stats = item
    return (-stats["profits"], -stats["wins"], -stats["active"], -stats["worst"],
            -row["plateau_score"], row["train_worst_drawdown"], row["key"])


def _signature(row):
    # Equal displayed training outcomes do not represent independent evidence.
    return tuple((m["total_roi"], m["max_drawdown_pct"], m["trade_count"])
                 for m in (row["training"], *row["train_blocks"]))


def select_fixed(ranking, benchmarks, issues, limit):
    """Compare every eligible row using only the windows available on the decision date."""
    if not issues and (not benchmarks or any(b is None for b in benchmarks)):
        issues = ["incomplete_quotes"]
    anchors = [(row, _selection(row, benchmarks)) for row in ranking
               if row["stable"] and row["training"]["trade_count"] and not issues
               and any(m["trade_count"] for m in row["train_blocks"])]
    anchors.sort(key=_order)
    groups = {}
    for row, stats in anchors:
        sig = _signature(row)
        if sig in groups:
            groups[sig]["same"] += 1
            continue
        groups[sig] = dict(
            key=row["key"], params=row["params"], stats=stats, same=1,
            training=compact(row["training"]), train_worst_drawdown=row["train_worst_drawdown"],
            neighbor_count=row["neighbor_count"], neighbor_passed=row["neighbor_passed"],
            plateau_score=row["plateau_score"], stable=True)
    distinct = list(groups.values())
    return dict(used=len(benchmarks), evaluated=len(ranking), eligible=len(anchors),
                distinct=len(distinct), issues=list(issues),
                all_profitable=sum(x["stats"]["profits"] == len(benchmarks) for x in distinct),
                all_won=sum(x["stats"]["wins"] == len(benchmarks) for x in distinct),
                diagnostics=distinct[:limit])


def checkpoint(screen):
    return dict(size=screen["evaluated"], eligible=screen["eligible"],
                keys=[m["key"] for m in screen["diagnostics"]])
