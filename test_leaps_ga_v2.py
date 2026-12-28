"""Regression tests for the opt-in research GA, without live broker calls."""
import json
import random
import unittest
from datetime import date, timedelta, datetime

from drawdown.leaps_option_ga import LeapsEvolutionConfig, LeapsIndividual, LeapsParamRanges, LeapsEntrySignal
from drawdown.leaps_option_ga_v2 import Evaluator, SearchSpace, evolve_leaps_parameters_v2
from test_leaps_parity import _deterministic_prices


class LeapsV2Test(unittest.TestCase):
    def setUp(self):
        self.start = date(2025, 1, 1)
        self.series = {"A": _deterministic_prices(self.start, 500),
                       "B": _deterministic_prices(self.start, 500, seed=42)}
        self.ind = LeapsIndividual(20, "both", 10, 1000, 50, 30, 900, 50, 50, 1)

    def test_reproducible_unique_and_no_global_random(self):
        config = LeapsEvolutionConfig(population_size=20, generations=4, seed=8)
        state = random.getstate()
        a = evolve_leaps_parameters_v2(self.series, config)
        b = evolve_leaps_parameters_v2(self.series, config)
        self.assertEqual(a, b)
        self.assertEqual(random.getstate(), state)
        self.assertEqual(a["total_evaluated"], 80)
        self.assertEqual(len({r["key"] for r in a["final_population"]}), 80)
        self.assertEqual(a["snapshots"][-1]["best_fitness"], a["best"]["fitness"])
        self.assertEqual(a["diagnostics"]["entry_groups"], 15)
        json.dumps(a, allow_nan=False)

    def test_custom_ranges_preserved(self):
        ranges = LeapsParamRanges(stage1_profit=(150, 200), stage2_profit=(120, 140),
                                  stage1_days=(25, 29), stage2_days=(26, 28))
        space = SearchSpace(ranges)
        rng = random.Random(9)
        config = LeapsEvolutionConfig(mutation_rate=1.0)
        for _ in range(100):
            group = rng.choice(space.groups)
            a, b = space.random(group, rng), space.random(group, rng)
            c = space.breed(group, a, b, rng, config)
            for ind in (a, b, c):
                self.assertTrue(150 <= ind.stage1_profit <= 200)
                self.assertTrue(120 <= ind.stage2_profit <= 140)
                self.assertTrue(25 <= ind.stage1_days < ind.stage2_days <= 28)
                self.assertTrue(26 <= ind.stage2_days <= 28)

    def test_impossible_and_exhausted_ranges(self):
        with self.assertRaises(ValueError):
            SearchSpace(LeapsParamRanges(stage1_days=(31, 32), stage2_days=(30, 31)))
        fixed = LeapsParamRanges(drawdown_threshold_pct=(15, 15), stage1_days=(10, 10),
            stage2_days=(30, 30), stage1_profit=(80, 80), stage2_profit=(60, 60),
            stage1_sell=(50, 50), stage2_sell=(50, 50), position_pct=(20, 20), cooldown_days=(5, 5))
        r = evolve_leaps_parameters_v2(self.series, LeapsEvolutionConfig(population_size=20, generations=3, seed=1), fixed)
        self.assertEqual(r["total_evaluated"], 3)
        self.assertTrue(r["diagnostics"]["exhausted"])
        self.assertEqual(r["snapshots"][-1]["best_fitness"], r["best"]["fitness"])

    def test_nav_not_cash_and_open_mark(self):
        ds = [self.start + timedelta(days=i) for i in (0, 2, 4, 5)]
        series = {"A": [(d, 100) for d in ds], "B": [(d, 100) for d in ds]}
        e1 = LeapsEntrySignal(ds[0], 100, 20, 1, 1)
        e2 = LeapsEntrySignal(ds[1], 100, 20, 1, 1)
        ev = Evaluator(series, start=ds[0], end=ds[-1])
        ev.entry_cache[(20, "both")] = [("A", e1), ("B", e2)]
        ev.paths[("A", ds[0])] = ((tuple((d, 100, 0.) for d in ds)), tuple(ds), False)
        ev.paths[("B", ds[1])] = ((tuple((d, 100, 0.) for d in ds[1:])), tuple(ds[1:]), False)
        r = ev.evaluate(self.ind, details=True)
        self.assertEqual(r["final_equity"], 10000)
        self.assertEqual(r["max_drawdown_pct"], 0)
        self.assertEqual(r["open_positions"], 2)
        self.assertEqual([t["symbol"] for t in r["trade_details"]], ["A", "B"])
        self.assertEqual(r["nav_curve"], [[d.isoformat(), 10000.] for d in ds])
        # Price moves between entry and exit must enter drawdown even without a sale.
        ev.paths[("A", ds[0])] = (tuple((d, 100, roi) for d, roi in zip(ds, [0, -80, -20, 0])), tuple(ds), False)
        ev.plans.clear()
        self.assertEqual(ev.evaluate(self.ind, details=True)["max_drawdown_pct"], 40)

    def test_cutoff_and_data_end_are_distinct(self):
        d0 = self.start
        d1 = d0 + timedelta(days=129)
        d2 = d0 + timedelta(days=132)
        e = LeapsEntrySignal(d0, 100, 20, 1, 1)
        ev = Evaluator({"A": [(d0, 100), (d1, 110), (d2, 112)]}, end=d2)
        t = ev.plan("A", e, self.ind)
        self.assertTrue(t.expired)
        self.assertEqual(t.sell_events[-1].date, d2)
        ev = Evaluator({"A": [(d0, 100), (d1, 110), (d2, 112)]}, end=d1)
        t = ev.plan("A", e, self.ind)
        self.assertFalse(t.expired)
        self.assertEqual(t.open_pct, 100)
        self.assertEqual(t.sell_events, ())

    def test_prior_price_warmup_and_common_horizon(self):
        start = self.start + timedelta(days=150)
        end = self.start + timedelta(days=300)
        ev = Evaluator(self.series, start=start, end=end)
        r = ev.evaluate(self.ind, details=True)
        self.assertEqual(r["nav_curve"][0][0], start.isoformat())
        self.assertEqual(r["nav_curve"][-1][0], end.isoformat())
        self.assertTrue(all(start.isoformat() <= t["entry_date"] <= end.isoformat() for t in r["trade_details"]))

    def test_cost_and_risk_penalty(self):
        ds = [self.start + timedelta(days=i) for i in (0, 2)]
        e = LeapsEntrySignal(ds[0], 100, 20, 1, 1)
        ev = Evaluator({"A": [(d, 100) for d in ds]}, cost_bps=100, risk_penalty=2)
        ev.entry_cache[(20, "both")] = [("A", e)]
        ev.paths[("A", e.date)] = (((ds[0], 100, 0.), (ds[1], 100, -50.)), tuple(ds), False)
        r = ev.evaluate(self.ind)
        self.assertLess(r["final_equity"], 7500)
        self.assertLess(r["fitness"], r["final_equity"] / 10000)

    def test_robust_folds_and_drawdown_constraint(self):
        cfg = LeapsEvolutionConfig(population_size=10, generations=3, seed=10)
        r = evolve_leaps_parameters_v2(self.series, cfg, robust_folds=3, max_drawdown_limit=20)
        self.assertEqual(r["config"]["robust_folds"], 3)
        self.assertEqual(len(r["best"]["fold_metrics"]), 3)
        self.assertEqual(r["snapshots"][-1]["best_fitness"], r["best"]["fitness"])
        for row in r["final_population"]:
            worst = max(m["max_drawdown_pct"] for m in [row, *row["fold_metrics"]])
            self.assertEqual(row["max_drawdown_constraint_met"], worst <= 20)
            if worst > 20:
                self.assertLess(row["fitness"], 0)
        self.assertEqual(r, evolve_leaps_parameters_v2(self.series, cfg, robust_folds=3, max_drawdown_limit=20))

    def test_input_validation(self):
        with self.assertRaises(ValueError):
            evolve_leaps_parameters_v2(self.series, LeapsEvolutionConfig(capital_mode="unlimited"))
        with self.assertRaises(ValueError):
            Evaluator({"A": [(self.start, 0)]})
        with self.assertRaises(ValueError):
            Evaluator({"A": [(self.start, 100), (self.start, 101)]})


if __name__ == "__main__":
    unittest.main()
