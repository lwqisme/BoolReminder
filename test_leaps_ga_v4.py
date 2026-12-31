"""V4 protocol invariants. Deterministic artificial series, no account or network."""
import json
import math
import random
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from drawdown import leaps_option_ga_v4 as v4
from drawdown.leaps_ga_sessions import NY, is_session, last_complete_session, sessions
from drawdown.leaps_option_ga import LeapsEntrySignal, LeapsEvolutionConfig, LeapsIndividual, LeapsParamRanges
from drawdown.leaps_option_ga_v3 import CoarseSpace

START, END = date(2020, 1, 1), date(2023, 12, 31)
BOUNDS = v4._periods(START, END)
SYMBOLS = ["TSM.US", "QQQ.US", "TSLA.US", "GOOGL.US"]
DAYS = sessions(START - timedelta(days=365), END)
DATA = {s: [(d, 100.) for d in DAYS] for s in SYMBOLS}
CONFIG = LeapsEvolutionConfig(population_size=12, generations=2, seed=7)


def run(data=DATA, **kwargs):
    return v4.evolve_leaps_parameters_v4(data, CONFIG, min_entry_date=START, end_date=END, **kwargs)


class Fake:
    calls = []
    dd = 5
    wf_trades = 3

    def __init__(self, series, start, end, capital, **kwargs):
        assert all(d <= end for pts in series.values() for d, _ in pts)
        if start < BOUNDS[4][0]:
            assert "TSM.US" not in series
        self.start, self.end, self.series, self.capital = start, end, series, capital
        self.keys = []
        self.calls.append((start, end, tuple(series), self.keys))

    def evaluate(self, ind, details=False):
        self.keys.append(ind.key)
        p = next(iter(self.series.values()))[-1][1]
        ret = (p - 100) + 25 + .1 * ind.position_pct
        trades = self.wf_trades if details and self.start < BOUNDS[4][0] else 8
        return dict(total_roi=ret, max_drawdown_pct=self.dd, cagr=16., trade_count=trades,
                    final_equity=self.capital * (1 + ret / 100), open_positions=0)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        Fake.calls, Fake.wf_trades, Fake.dd = [], 3, 5

    def fake(self, data=DATA):
        with patch.object(v4, "Evaluator", Fake):
            return run(data)["v4_report"]

    def test_sessions_holidays_early_close_and_weekends(self):
        self.assertTrue(is_session(date(2021, 12, 31)))
        self.assertFalse(is_session(date(2025, 1, 9)))
        self.assertFalse(is_session(date(2026, 4, 3)))
        self.assertEqual(last_complete_session(datetime(2026, 12, 29, 11, tzinfo=NY)), date(2026, 12, 28))
        self.assertEqual(last_complete_session(datetime(2026, 12, 24, 13, tzinfo=NY)), date(2026, 12, 24))
        self.assertEqual(last_complete_session(datetime(2026, 12, 27, 22, tzinfo=NY)), date(2026, 12, 24))

    def test_calendar_splits_no_overlap(self):
        for n in range(1000, 1021):
            b = v4._periods(START, START + timedelta(days=n-1))
            self.assertEqual(b[0][0], START)
            self.assertEqual(b[4][0], START + timedelta(days=3*n//4))
            self.assertEqual(b[4][1], START + timedelta(days=n-1))
            self.assertTrue(all(a[1] + timedelta(days=1) == c[0] for a, c in zip(b, b[1:])))

    def test_budget_includes_neighbors_seed_and_no_global_rng(self):
        state = random.getstate()
        space = CoarseSpace(LeapsParamRanges())
        p, edges = v4._pool(space, 7, 450)
        self.assertEqual((p, edges), v4._pool(space, 7, 450))
        self.assertNotEqual(list(p), list(v4._pool(space, 9, 450)[0]))
        self.assertEqual(len(p), 450)
        self.assertTrue(all(set(n) <= set(p) for n in edges.values()))
        self.assertGreaterEqual(sum(len(n) >= 4 for n in edges.values()), 60)
        self.assertIn(5, {c.position_pct for c in p.values()})
        self.assertEqual(state, random.getstate())
        cfg = LeapsEvolutionConfig(population_size=100, generations=20)
        with patch.object(v4, "Evaluator", Fake):
            r = v4.evolve_leaps_parameters_v4(DATA, cfg, min_entry_date=START, end_date=END)
        self.assertEqual(r["total_evaluated"], 450)
        self.assertTrue(all(set(keys) <= set(p) for _, _, _, keys in Fake.calls))

    def test_tiny_space_and_neighbors_cannot_self_validate(self):
        single = LeapsParamRanges.from_dict({k: [v[0], v[0]] for k, v in
                                             vars(LeapsParamRanges()).items()})
        with patch.object(v4, "Evaluator", Fake):
            r = v4.evolve_leaps_parameters_v4(DATA, CONFIG, single, min_entry_date=START, end_date=END)
        self.assertEqual(r["total_evaluated"], 3)  # three entry modes
        report = r["v4_report"]
        self.assertEqual(len(report["training"]["diagnostics"]), 3)
        self.assertEqual(report["status"], "insufficient")
        self.assertIn("few_neighbors", report["reasons"])
        self.assertIsNone(report["frozen"])

    def test_score_units_shrink_and_inactive_windows(self):
        def m(mult, dd, n):
            return dict(final_equity=10000*mult, max_drawdown_pct=dd, trade_count=n)
        bounds = [(START, START + timedelta(days=365)), (START+timedelta(days=366), START+timedelta(days=731))]
        terms = v4._score(m(2, 10, 8), [m(1.5, 20, 4), m(1.1, 12, 4)], 10000, bounds)
        g1, g2 = math.log(1.5)*365.25/365, math.log(1.1)*365.25/365
        raw = .75*math.log(2)*365.25/731 + .25*(g1+g2)/2 - .5*.20 - .25*(g1-g2)/2/math.sqrt(2)
        self.assertAlmostEqual(terms["score"], raw*8/12)
        self.assertAlmostEqual(terms["drawdown"], .2)
        self.assertIsNone(v4._score(m(1, 0, 0), [m(1, 0, 0)]*2, 10000, bounds)["score"])
        loss = v4._score(m(.8, 30, 2), [m(1, 0, 0), m(.8, 30, 2)], 10000, bounds)
        self.assertEqual(loss["active_windows"], 1)
        self.assertEqual(loss["score"], loss["raw_score"])

    def test_causal_order_single_freeze_and_no_preset(self):
        with patch.object(v4, "Evaluator", Fake):
            result = run()
        r = result["v4_report"]
        self.assertEqual(r["status"], "passed")
        self.assertIsNone(result["best"])
        self.assertEqual(result["final_population"], [])
        self.assertEqual(r["sealed_symbols"], ["TSM.US"])
        self.assertEqual([len(x[-1]) for x in Fake.calls], [24, 24, 24, 5, 5, 24, 24, 5, 5, 24, 24, 5, 1, 1])
        self.assertEqual(Fake.calls[-3][:2], (START, BOUNDS[3][1]))
        self.assertEqual(result["diagnostics"]["comparison_tests"], 8)
        for i, k in [(4, 2), (8, 3)]:
            fold = r["folds"][k - 2]
            expected = [row["key"] for row in fold["training"]["diagnostics"]]
            self.assertEqual(Fake.calls[i - 1][-1], expected)
            self.assertEqual(Fake.calls[i][-1], expected)
            self.assertEqual(fold["key"], expected[0])
            self.assertEqual(list(fold["alternatives"]), expected[1:])
            self.assertEqual(Fake.calls[i][:2], BOUNDS[k])
            self.assertTrue(all(end < BOUNDS[k][0] for _, end, _, _ in Fake.calls[:i]))
        for item in Fake.calls[-2:]:
            self.assertEqual(item[:2], BOUNDS[4])
            self.assertEqual(item[-1], [r["frozen"]["key"]])
        json.dumps(result, allow_nan=False)

    def test_explanations_reconcile_and_cannot_promote_runners_up(self):
        original = self.fake()
        for t in [f["training"] for f in original["folds"]] + [original["training"]]:
            self.assertGreaterEqual(t["enough_variations"], t["counts"]["stable"])
            for row in t["diagnostics"]:
                proof = row["evidence"]
                self.assertEqual(proof["active"], 24)
                self.assertEqual(proof["risk_rank"], 1)  # tied risk for every rule
                self.assertEqual(proof["profitable_windows"], len(row["train_blocks"]))
                variants = proof["variations"]
                self.assertEqual(len(variants), row["neighbor_count"])
                self.assertEqual(sum(not x["reasons"] for x in variants), row["neighbor_passed"])
                self.assertTrue(all(x["changed"] for x in variants))
                if row["stable"]:
                    self.assertAlmostEqual(sum(proof["points"].values()), row["plateau_score"])
                else:
                    self.assertIsNone(proof["points"])
        simulate = v4._simulate

        def extreme(prices, interval, pool, *args, **kwargs):
            results = simulate(prices, interval, pool, *args, **kwargs)
            if kwargs.get("curve") and len(pool) == 5 and interval in BOUNDS[2:4]:
                for other in list(results.values())[1:]:
                    other.update(total_roi=700, max_drawdown_pct=99, trade_count=200,
                                 final_equity=80000)
            return results

        with patch.object(v4, "_simulate", side_effect=extreme):
            rerun = self.fake()
            for a, b in zip(original["folds"], rerun["folds"]):
                self.assertNotEqual(a["alternatives"], b["alternatives"])
                for k in ("key", "training", "test", "status", "reasons"):
                    self.assertEqual(a[k], b[k])
            for k in ("status", "walk_forward", "frozen", "holdout", "unseen_symbol_holdout"):
                self.assertEqual(original[k], rerun[k])
            Fake.wf_trades = 1
            self.assertFalse(self.fake()["holdout_evaluated"])

    def test_future_and_unseen_cannot_affect_training_or_neighbors(self):
        before = self.fake()
        def changed(from_date, symbols):
            return {s: [(d, 1. if d >= from_date and s in symbols else p) for d, p in pts]
                    for s, pts in DATA.items()}
        for i in (0, 1):
            later = self.fake(changed(BOUNDS[i+2][0], SYMBOLS))
            self.assertEqual(before["folds"][i]["training"], later["folds"][i]["training"])
        for modified in [changed(BOUNDS[4][0], SYMBOLS), changed(DAYS[0], ["TSM.US"])]:
            later = self.fake(modified)
            for field in ("training", "folds", "frozen", "pool_hash", "config_hash", "fixed"):
                self.assertEqual(before[field], later[field])
            self.assertNotEqual(before["data_hash"], later["data_hash"])
            self.assertEqual(later["status"], "failed")
            self.assertEqual(later["unseen_symbol_holdout"]["status"], "failed")

    def test_no_validation_support_or_excess_dd_keeps_holdout_closed(self):
        Fake.wf_trades = 1
        r = self.fake()
        self.assertEqual(r["status"], "insufficient")
        self.assertIsNone(r["holdout"])
        self.assertTrue(all(call[1] < BOUNDS[4][0] for call in Fake.calls))
        Fake.dd = 40.01
        r = self.fake()
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["training"]["counts"]["drawdown"], 24)
        self.assertTrue(r["folds"][0]["diagnostic_only"])
        self.assertFalse(r["holdout_evaluated"])

    def test_no_trade_insufficient_real_engine_and_missing_prices(self):
        r = run()["v4_report"]
        self.assertEqual(r["status"], "insufficient")
        self.assertEqual(len(r["training"]["diagnostics"]), 5)
        self.assertEqual(r["training"]["counts"]["no_score"], 24)
        self.assertEqual(r["training"]["counts"]["no_trades"], 24)
        self.assertTrue(all(x["train_score"] is None for x in r["training"]["diagnostics"]))
        for row in r["training"]["diagnostics"]:
            self.assertEqual(row["evidence"]["active"], 0)
            self.assertIsNone(row["evidence"]["return_rank"])
            self.assertIsNone(row["evidence"]["risk_rank"])
            self.assertIsNone(row["evidence"]["points"])
        self.assertEqual(r["training"]["counts"]["nonpositive_score"], 0)
        self.assertIsNone(r["holdout"])
        for pts in ([], [(START, float("nan"))], [(START, 1.)]*2):
            with self.assertRaises(ValueError):
                run({**DATA, "TSLA.US": pts})
        incomplete = self.fake({**DATA, "QQQ.US": DATA["QQQ.US"][240:]})
        self.assertIn("warmup", incomplete["reasons"])
        gap = self.fake({**DATA, "QQQ.US": DATA["QQQ.US"][:400]+DATA["QQQ.US"][401:]})
        self.assertIn("incomplete_quotes", gap["reasons"])

    def test_only_time_holdout_and_unseen_no_trade(self):
        r = self.fake({s: DATA[s] for s in SYMBOLS[1:]})
        self.assertEqual(r["holdout"]["status"], "passed")
        self.assertIn("no_sealed_symbols", r["reasons"])
        self.assertIsNone(r["unseen_symbol_holdout"])
        self.assertEqual(v4._verdict(dict(trade_count=0, max_drawdown_pct=0, total_roi=0), 40, 2)[0],
                         "insufficient")

    def test_incomplete_session_is_not_in_replay_or_hash(self):
        cut = DAYS[-2]
        a, b = run(complete_through=cut), run({k: v[:-1] for k, v in DATA.items()}, complete_through=cut)
        self.assertEqual(a["v4_report"], b["v4_report"])
        self.assertEqual(a["v4_report"]["coverage"]["symbols"]["TSLA.US"]["end"], cut.isoformat())

    def test_actual_mark_to_market_at_boundary_and_cost(self):
        data = {"A": [(d, 100. if i < 140 else 72.) for i, d in enumerate(DAYS[:160])]}
        ind = LeapsIndividual(15., "touch", 20, 90., 50., 60, 50., 50., 10., 20)
        def check(source, cost):
            return v4._simulate(source, (DAYS[135], DAYS[142]), {ind.key: ind}, 10000, cost, curve=True)[ind.key]
        r = check(data, 100)
        self.assertEqual(r["open_positions"], 1)
        self.assertEqual(r["trade_count"], 1)
        self.assertEqual(r["activity"]["active_days"], 3)
        self.assertAlmostEqual(r["activity"]["purchases"][0]["pnl"], r["final_equity"] - 10000, places=1)
        self.assertEqual(r["nav_curve"][-1][0], DAYS[142].isoformat())
        self.assertEqual(r["nav_curve"][5][1], round(9000 + 1000 / 1.01, 2))
        self.assertLess(r["final_equity"], check(data, 0)["final_equity"])
        self.assertEqual(r, check({"A": data["A"][:143]+[(DAYS[143], 5000.)]}, 100))

    def test_equal_dollar_buy_hold_not_daily_rebalanced(self):
        data = {"A": list(zip(DAYS, [100, 200, 100])), "B": list(zip(DAYS, [100, 100, 100]))}
        self.assertEqual(v4._benchmark(data, (DAYS[0], DAYS[2])),
                         {"total_roi": 0., "max_drawdown_pct": 33.33})

    def test_guarded_delay_reservations_and_no_execution_after_window_end(self):
        data = {s: [(d, float(i+1)) for i, d in enumerate(DAYS[:430])] for s in "ABC"}
        data["D"] = [(d, float(500-i)) for i, d in enumerate(DAYS[:430])]
        signals = [(s, LeapsEntrySignal(DAYS[i], float(i+1), 15., 1., 1.))
                   for i, s in [(200,"D"), (201,"A"), (210,"A"), (220,"B"),
                                (230,"C"), (350,"C"), (429,"B")]]
        e = v4.GuardedEvaluator(data, start=DAYS[200], end=DAYS[429])
        with patch.object(v4.Evaluator, "entries", return_value=signals):
            e.cooldown = 5
            rows = e.entries((15, "touch"))
            self.assertEqual([(s, x.date) for s, x in rows],
                             [("A", DAYS[202]), ("B", DAYS[221]), ("C", DAYS[351])])
            self.assertEqual(rows[0][1].price, 203.)
            e.cooldown = 60
            self.assertEqual(len(e.entries((15, "touch"))), 2)

    def test_guarded_budget_cap_and_preheat(self):
        r = run(guarded=True, max_drawdown_limit=30)
        self.assertEqual(r["config"]["param_ranges"]["position_pct"], (5, 7.5))
        self.assertEqual(r["v4_report"]["limits"]["warmup"], 200)
        self.assertEqual(r["v4_report"]["status"], "insufficient")
        with self.assertRaisesRegex(ValueError, "仓位下限"):
            run(guarded=True, param_ranges=LeapsParamRanges(position_pct=(15, 30)))


if __name__ == "__main__":
    unittest.main()
