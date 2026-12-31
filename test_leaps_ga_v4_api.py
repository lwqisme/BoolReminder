"""Exercise the HTTP contract, migration markup and production-free result renderer."""
import json
import subprocess
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from web.app import app
import drawdown.position_strategy as ps
from test_leaps_ga_v4 import DATA, DAYS, START, END, Fake, CONFIG, run
from test_leaps_ga_v2_api import _InlineScripts
from drawdown import leaps_option_ga_v4 as v4

URL = "/api/strategy-lab/parameter-lab/leaps-ga-evolve"
RULE = dict(algorithm_version="leaps-v4.0", cost_bps=100, max_drawdown_limit=40,
            params=dict(drawdown_threshold_pct=15, entry_mode="touch",
                        stage1_days=20, stage1_profit=100, stage1_sell=40,
                        stage2_days=90, stage2_profit=80, stage2_sell=50,
                        position_pct=10, cooldown_days=10))


class ApiTest(unittest.TestCase):
    def setUp(self):
        def quotes(ctx, sym, start, end):
            return [SimpleNamespace(timestamp=datetime.combine(d, datetime.min.time()), close=p)
                    for d, p in DATA.get(sym, []) if start <= d <= end]
        self.client = app.test_client()
        self.body = dict(symbols=["TSM", "QQQ.US", "GOOGL", "TSLA.US"],
                         engine_version="v4", start=str(START), end=str(END),
                         population_size=CONFIG.population_size, generations=CONFIG.generations)
        self.enterContext(patch.object(ps, "build_longbridge_quote_context", return_value=object()))
        self.enterContext(patch.object(ps, "fetch_longbridge_daily_candles", side_effect=quotes))

    def test_offline_price_only_and_v4_no_live_payload(self):
        prices = self.client.post(URL, json={**self.body, "price_only": True}).get_json()
        self.assertEqual(set(prices["price_series_by_symbol"]), set(DATA))
        for settings, guarded in [({}, True), ({"guarded": False}, False)]:
            res = self.client.post(URL, json={**self.body, **settings})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True)[:200])
            doc = res.get_json()
            self.assertNotIn("price_series_by_symbol", doc)
            result = doc["result"]
            self.assertEqual(result["config"]["guarded"], guarded)
            self.assertEqual(result["config"]["seed"], 7)
            self.assertIsNone(result["best"])
            self.assertEqual(result["v4_report"]["sealed_symbols"], ["TSM.US"])
            self.assertEqual(result["v4_report"]["status"], "insufficient")

    def test_request_guards_do_not_drop_or_reassign(self):
        for change in [dict(symbols=["AAA.US", "TSLA"]), dict(symbols=["TSLA","TSLA.US"]),
                       dict(symbols=["QQQ.US", "0700.HK"]), dict(symbols=["TSLA260911C00002000"]),
                       dict(guarded="false"), dict(total_capital=0), dict(max_drawdown_limit=0),
                       dict(capital_mode="unlimited"), dict(cost_bps=501), dict(end="2018-01-01"),
                       dict(param_ranges={"position_pct": [15, 40]})]:
            with self.subTest(change=change):
                response = self.client.post(URL, json={**self.body, **change})
                self.assertEqual(response.status_code, 400)
                self.assertFalse(response.get_json()["success"])

    def test_choose_first_fetches_prices_only_up_to_cutoff(self):
        body = dict(self.body, mode="shortlist", total_capital=10000, end="2022-12-31", guarded=False)
        with patch.object(v4, "_split_symbols", side_effect=AssertionError):
            response = self.client.post(URL, json=body)
        self.assertEqual(response.status_code, 200)
        result = response.get_json()["result"]
        self.assertEqual(result["mode"], "shortlist")
        self.assertEqual(result["diagnostics"]["comparison_tests"], 0)
        self.assertIsNone(result["best"])
        report = result["v4_report"]
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["development_symbols"], sorted(DATA))
        self.assertEqual(report["sealed_symbols"], [])
        self.assertFalse(report["holdout_evaluated"])
        self.assertEqual(report["folds"], [])
        self.assertEqual(set(report["fixed"]["screens"]), {"all"})
        self.assertEqual(report["fixed"]["later"], {})
        self.assertEqual(report["fixed"]["periods"][-1]["end"], body["end"])
        self.assertNotIn("holdout", report)
        self.assertIsNone(report["training"]["selected"])  # flat series, no buys
        self.assertEqual(len(report["coverage"]["windows"]), 4)
        self.assertEqual(report["coverage"]["windows"][-1]["end"], body["end"])
        self.assertEqual(report["training"]["end"], body["end"])
        fetches = ps.fetch_longbridge_daily_candles.call_args_list
        self.assertEqual(len(fetches), len(DATA))
        self.assertTrue(all(str(c.args[3]) == body["end"] for c in fetches))
        for row in report["training"]["diagnostics"]:
            self.assertTrue(all(d <= body["end"] for d, _ in row["training"]["nav_curve"]))

    def test_batch_replay_matches_one_by_one_without_reselection(self):
        base = dict(self.body, total_capital=17000, start="2023-01-01", end="2023-12-29")
        for name in ("_pool", "_split_symbols", "_train", "_periods", "_selection_periods"):
            self.enterContext(patch.object(v4, name, side_effect=AssertionError(name)))
        for version in ("leaps-v4.0", "leaps-v4.1"):
            rules = [dict(RULE, algorithm_version=version, params=dict(RULE["params"], cooldown_days=n))
                     for n in (15, 5, 20, 10, 25)]
            body = dict(base, mode="compare", rules=rules, trained_through="2022-12-31")
            with patch.object(v4, "_simulate", wraps=v4._simulate) as sim:
                response = self.client.post(URL, json=body)
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:200])
                sim.assert_called_once()
                self.assertEqual(len(sim.call_args.args[2]), 5)
            result = response.get_json()["result"]
            self.assertEqual(result["mode"], "compare")
            self.assertEqual(result["total_evaluated"], 5)
            self.assertNotIn("best", result)
            self.assertNotIn("v4_report", result)
            self.assertEqual(result["benchmark"]["nav_curve"][0][1], 17000)
            self.assertEqual(len(result["comparisons"]), 5)
            for row, rule in zip(result["comparisons"], rules):
                single = self.client.post(URL, json=dict(base, mode="replay", rule=rule)).get_json()["result"]
                self.assertEqual(row["params"], rule["params"])
                self.assertEqual(row["metrics"], single["metrics"])
                self.assertEqual(single["config"], result["config"])
                self.assertEqual(single["data_hash"], result["data_hash"])

    def test_calendar_comparison_preserves_locked_order_and_daily_boundaries(self):
        rules = [dict(RULE, params=dict(RULE["params"], cooldown_days=n)) for n in (20, 10)]
        body = dict(self.body, mode="compare", start="2021-10-07", end="2023-04-21",
                    trained_through="2021-10-06", rules=rules, total_capital=10000)
        with patch.object(v4, "_pool", side_effect=AssertionError("reselected")):
            plain = self.client.post(URL, json=body).get_json()["result"]
            result = self.client.post(URL, json=dict(body, fixed_periods=True)).get_json()["result"]
            years = result.pop("years")
            rolling = result.pop("rolling")
            self.assertEqual([p["start"] for p in rolling], ["2022-01-01", "2022-04-01"])
            self.assertEqual(rolling[0], years[1])
            self.assertEqual(result, plain)
            self.assertEqual([(p["start"], p["end"]) for p in years],
                             [("2021-10-07", "2021-12-31"), ("2022-01-01", "2022-12-31"),
                              ("2023-01-01", "2023-04-21")])
            for y in years + rolling[1:]:
                self.assertFalse(y["issues"])
                self.assertEqual(set(y["results"]), {row["key"] for row in plain["comparisons"]})
                self.assertEqual(y["benchmark"]["total_roi"], 0)
                for rule, row in zip(rules, result["comparisons"]):
                    self.assertEqual(row["params"], rule["params"])
                    single = dict(self.body, mode="replay", start=y["start"], end=y["end"],
                                  total_capital=10000, rule=rule)
                    replay = self.client.post(URL, json=single).get_json()["result"]
                    self.assertEqual(y["results"][row["key"]], v4.compact(replay["metrics"]))

    def test_reject_broken_selection_or_overlap_before_fetch(self):
        body = dict(self.body, mode="compare", rules=[RULE], total_capital=10000,
                    start="2023-01-01", end="2023-12-29", trained_through="2022-12-31")
        cases = [dict(mode="shortlist"), dict(mode="replay"), dict(rule=RULE), dict(price_only=True),
                 dict(trained_through=None), dict(trained_through="2023-01-01"), dict(start="2023-01-02"),
                 dict(engine_version="v2"), dict(capital_mode="unlimited"), dict(total_capital=False)]
        for rules in ([], None, [RULE, RULE], [RULE]*6, [RULE, {}], RULE,
                      [RULE, dict(RULE, cost_bps=0)], [RULE, dict(RULE, max_drawdown_limit=30)],
                      [RULE, dict(RULE, algorithm_version="leaps-v4.1")]):
            cases.append(dict(rules=rules))
        for change in cases:
            with self.subTest(change=change):
                self.assertEqual(self.client.post(URL, json={**body, **change}).status_code, 400)
        ps.build_longbridge_quote_context.assert_not_called()
        missing = self.client.post(URL, json=dict(body, symbols=["QQQ.US", "MISSING.US"]))
        self.assertEqual(missing.status_code, 400)
        self.assertIn("MISSING.US", missing.get_json()["message"])

    def test_bookmark_does_not_search_split_or_inherit_current_engine_settings(self):
        body = dict(self.body, mode="replay", total_capital=23000, start=str(DAYS[420]), end=str(DAYS[420]))
        for method in ("_pool", "_train", "_split_symbols", "_periods"):
            self.enterContext(patch.object(v4, method, side_effect=AssertionError(method)))
        for guarded in (False, True):
            rule = dict(RULE, algorithm_version="leaps-v4.1" if guarded else "leaps-v4.0")
            with patch.object(v4, "_simulate", wraps=v4._simulate) as sim:
                response = self.client.post(URL, json=dict(body, rule=rule, guarded=not guarded, cost_bps=3))
                self.assertEqual(response.status_code, 200)
                sim.assert_called_once()
                self.assertEqual(sim.call_args.kwargs["guarded"], guarded)
                self.assertEqual(len(sim.call_args.args[2]), 1)
                self.assertEqual(sim.call_args.args[4], 100)
            result = response.get_json()["result"]
            self.assertEqual((result["mode"], result["total_evaluated"]), ("replay", 1))
            self.assertEqual(result["params"], RULE["params"])
            self.assertEqual(result["config"]["symbols"], sorted(DATA))
            self.assertEqual(result["metrics"]["nav_curve"], [[str(DAYS[420]), 23000]])
            self.assertEqual(result["metrics"]["trade_count"], 0)
            self.assertNotIn("best", result)
            self.assertNotIn("v4_report", result)
            self.assertNotIn("price_series_by_symbol", response.get_json())

    def test_replay_uses_saved_cost_actual_purchases_and_no_future_data(self):
        pts = [(d, 100. if i < 340 else 72.) for i, d in enumerate(DAYS[:360])]
        rule = v4.ReplayRule.parse(RULE)
        def replay(data, version=rule):
            return v4.replay_leaps_v4({"QQQ.US": data}, version, start=DAYS[335],
                                      end=DAYS[350], complete_through=DAYS[342], capital=10000.)
        result = replay(pts)
        self.assertEqual(result, replay(pts[:343] + [(DAYS[343], 100000.)]))
        self.assertEqual(result["metrics"]["trade_count"], 1)
        self.assertEqual(result["metrics"]["activity"]["purchases"][0]["entry"], str(DAYS[340]))
        self.assertEqual(result["metrics"]["nav_curve"][-1][0], str(DAYS[342]))
        self.assertLess(result["metrics"]["final_equity"], 10000)
        guarded = v4.ReplayRule.parse(dict(RULE, algorithm_version="leaps-v4.1"))
        self.assertEqual(replay(pts, guarded)["metrics"]["trade_count"], 0)
        with self.assertRaises(ValueError):
            v4.replay_leaps_v4({"QQQ.US": pts}, rule, start=END, end=END,
                               complete_through=END, capital=10000)

    def test_replay_rejects_invalid_bookmarks_before_requesting_data(self):
        body = dict(self.body, mode="replay", total_capital=10000, rule=RULE)
        cases = [dict(rule=None), dict(mode="unknown"), dict(engine_version="v2"), dict(price_only=True),
                 dict(token="bad", rule={}), dict(total_capital=True), dict(total_capital=0),
                 dict(capital_mode="unlimited"), dict(rule=dict(RULE, algorithm_version="leaps-v5")),
                 dict(rule=dict(RULE, cost_bps=501)), dict(rule=dict(RULE, params={})),
                 dict(rule=dict(RULE, max_drawdown_limit=0)), dict(rule=dict(RULE, symbols=["QQQ.US"])),
                 dict(rule=dict(RULE, algorithm_version="leaps-v4.1", max_drawdown_limit=20))]
        for change in [dict(entry_mode="invalid"), dict(stage1_days=90), dict(stage2_days=0),
                       dict(stage1_profit=80), dict(position_pct=101), dict(cooldown_days=1.5),
                       dict(stage2_sell=0), dict(guarded=True), dict(drawdown_threshold_pct=False)]:
            cases.append(dict(rule=dict(RULE, params=dict(RULE["params"], **change))))
        for change in cases:
            with self.subTest(change=change):
                self.assertEqual(self.client.post(URL, json={**body, **change}).status_code, 400)
        ps.build_longbridge_quote_context.assert_not_called()
        missing = self.client.post(URL, json=dict(body, symbols=["QQQ.US", "MISSING.US"]))
        self.assertEqual(missing.status_code, 400)
        self.assertIn("MISSING.US", missing.get_json()["message"])

    def test_preview_scripts_and_isolation(self):
        with patch.dict(app.config, LEAPS_PREVIEW=True):
            page = self.client.get("/strategy-lab/parameter-lab").get_data(as_text=True)
        self.assertIn('value="v4" checked', page)
        self.assertIn('leapsV2Preview:', page)
        self.assertIn('leaps_ga_v4.js', page)
        self.assertLess(page.index('leaps_ga_favorites.js'), page.index('leaps_ga_v4.js'))
        self.assertLess(page.index('leaps_ga_archive.js'), page.index('leaps_ga_review.js'))
        self.assertLess(page.index('leaps_ga_review.js'), page.index('leaps_ga_v4.js'))
        self.assertIn('leaps_ga_review.css', page)
        self.assertIn('id="leapsPickFirst"', page)
        self.assertIn('id="leapsCutoff"', page)
        self.assertIn('id="leapsFavorites"', page)
        self.assertIn('id="leapsReplayResults"', page)
        for engine in ('python', 'worker', 'v2', 'v3'):
            self.assertIn(f'value="{engine}"', page)
        parser = _InlineScripts()
        parser.feed(page)
        for script in parser.scripts:
            subprocess.run(["node", "--check"], input=script, text=True, check=True)
        normal = self.client.get("/strategy-lab/parameter-lab").get_data(as_text=True)
        self.assertNotIn("leapsV2Preview:", normal)
        self.assertIn('value="worker" checked', normal)

    def test_renderer_empty_success_failure_and_escaping(self):
        empty = run()
        Fake.dd, Fake.wf_trades = 5, 3
        with patch.object(v4, "Evaluator", Fake):
            good = run(include_years=True)
            with patch.object(Fake, "dd", 48):
                failed = run()
        self.assertEqual(good["v4_report"]["status"], "passed")
        self.assertEqual(failed["v4_report"]["status"], "failed")
        empty["v4_report"]["coverage"]["symbols"]["<img onerror=bad>"] = empty["v4_report"]["coverage"]["symbols"].pop("TSM.US")
        proc = subprocess.run(["node", "test_leaps_v4_render.cjs"], input=json.dumps([empty, good, failed]),
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[:700])


if __name__ == "__main__":
    unittest.main()
