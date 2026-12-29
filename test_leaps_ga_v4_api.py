"""Exercise the HTTP contract, migration markup and production-free result renderer."""
import json
import subprocess
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from web.app import app
import drawdown.position_strategy as ps
from test_leaps_ga_v4 import DATA, START, END, Fake, CONFIG, run
from test_leaps_ga_v2_api import _InlineScripts
from drawdown import leaps_option_ga_v4 as v4

URL = "/api/strategy-lab/parameter-lab/leaps-ga-evolve"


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

    def test_preview_scripts_and_isolation(self):
        with patch.dict(app.config, LEAPS_PREVIEW=True):
            page = self.client.get("/strategy-lab/parameter-lab").get_data(as_text=True)
        self.assertIn('value="v4" checked', page)
        self.assertIn('leapsV2Preview:', page)
        self.assertIn('leaps_ga_v4.js', page)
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
            good = run()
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
