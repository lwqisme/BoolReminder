"""Integration tests using Flask client and deterministic quotes, no network."""
import subprocess
import unittest
from datetime import date, datetime
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import patch

from web.app import app
import drawdown.position_strategy as ps
from test_leaps_parity import _deterministic_prices


class _InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            attrs = dict(attrs)
            if not attrs.get("src") and attrs.get("type", "") in ("", "text/javascript", "application/javascript"):
                self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.current is not None:
            self.scripts.append("".join(self.current))
            self.current = None


class LeapsV2ApiTest(unittest.TestCase):
    def setUp(self):
        data = _deterministic_prices(date(2024, 1, 1), 650)

        def candles(ctx, symbol, start, end):
            return [SimpleNamespace(timestamp=datetime.combine(d, datetime.min.time()), close=p)
                    for d, p in data if start <= d <= end]

        self.quote = patch.object(ps, "build_longbridge_quote_context", return_value=object())
        self.fetch = patch.object(ps, "fetch_longbridge_daily_candles", side_effect=candles)
        self.quote.start()
        self.fetch.start()
        self.addCleanup(self.quote.stop)
        self.addCleanup(self.fetch.stop)
        self.client = app.test_client()
        self.payload = {"symbols": ["AAPL.US"], "start": "2024-06-01", "end": "2025-09-01",
                        "population_size": 4, "generations": 2, "seed": 42}
        self.url = "/api/strategy-lab/parameter-lab/leaps-ga-evolve"

    def test_legacy_and_v2_are_explicitly_separate(self):
        legacy = self.client.post(self.url, json=self.payload)
        self.assertEqual(legacy.status_code, 200)
        self.assertNotIn("engine_version", legacy.get_json()["result"]["config"])
        v2 = self.client.post(self.url, json={**self.payload, "engine_version": "v2",
                                             "max_drawdown_limit": 40, "cost_bps": 100})
        self.assertEqual(v2.status_code, 200)
        r = v2.get_json()
        self.assertEqual(r["result"]["config"]["engine_version"], "v2")
        self.assertEqual(r["result"]["config"]["max_drawdown_limit"], 40)
        self.assertEqual(r["result"]["total_evaluated"], 8)
        self.assertEqual(r["result"]["config"]["robust_folds"], 3)
        self.assertIn("nav_curve", r["result"]["best"])
        self.assertIn("price_series_by_symbol", r)
        bad = self.client.post(self.url, json={**self.payload, "engine_version": "v2", "capital_mode": "unlimited"})
        self.assertEqual(bad.status_code, 400)

    def test_rendered_page_and_javascript(self):
        response = self.client.get("/strategy-lab/parameter-lab")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('value="v2"', html)
        self.assertIn('id="leapsV2DD"', html)
        parser = _InlineScripts()
        parser.feed(html)
        self.assertTrue(parser.scripts)
        for script in parser.scripts:
            proc = subprocess.run(["node", "--check"], input=script, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
