"""Report fixtures are synthetic. No production ledger or network access needed."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from trade_sync import broker_sync as sync, store
from trade_sync import portfolio_quotes as quotes
from trade_sync.broker_feeds import FeedError, fill
from trade_sync.portfolio import load_report, match_lots, summarize
from web.portfolio import portfolio

OPTION = "ABC280121C00120000.US"


def original(index, qty, price, when, side="buy", symbol="ABC"):
    return dict(source_row_index=index, symbol=symbol, shares=qty, price=price,
                longbridge_symbol=symbol if symbol.endswith(".US") else symbol + ".US",
                amount=qty * price * (100 if symbol.endswith(".US") else 1),
                trade_date=when, side=side, note="unrelated private note")


def trade(n, side, qty, price, when, symbol="ABC", broker="ibkr", at="100000"):
    return fill(broker, str(n), symbol, date.fromisoformat(when), side, qty, price, at)


class MatchingTests(unittest.TestCase):
    def test_same_row_beats_fifo_and_partial_sale_preserves_cost(self):
        first = original(7, 4, 10, "2025-01-01")
        other = original(8, 3, 15, "2025-02-01")
        sale = original(8, 3, 12, "2025-02-07", "sell")
        more = trade(1, "sell", 1.5, 11, "2025-03-01")
        opened, closed = match_lots([sale, first, other], [more], {}, {7: D(80)})
        self.assertEqual((opened[0].qty, opened[0].cost), (D("2.5"), 25))
        self.assertEqual(opened[0].target, 50)
        self.assertEqual([lot.cost for lot in closed], [45, 15])
        sold = summarize(closed, sold=True)[0]
        self.assertEqual((sold["cost"], sold["value"], sold["pnl"]), (60, 52.5, -7.5))
        self.assertEqual(sold["rate"], -.125)
        holding = summarize(opened, quotes={"ABC": {"price": D(12)}})[0]
        self.assertEqual((holding["remaining"], holding["pnl"], holding["rate"]), (25, 5, .2))

    def test_sale_spans_lots_conserves_amounts(self):
        history = [original(3, 1, 10, "2026-01-01"), original(2, 4, 15, "2026-01-03")]
        opened, closed = match_lots(history, [trade(1, "sell", 3, 12, "2026-01-09")], {}, {})
        self.assertEqual([x.qty for x in closed], [1, 2])
        self.assertEqual(sum(x.proceeds for x in closed), 36)
        self.assertEqual(sum(x.cost for x in opened + closed), 70)
        self.assertEqual(summarize(closed, sold=True)[0]["pnl"], -4)
        self.assertEqual(summarize(opened)[0]["cost"], 30)

    def test_same_day_orders_do_not_cross_brokers(self):
        buys = [trade(2, "buy", 1, 7, "2026-01-01", broker="longbridge"),
                trade(1, "buy", 1, 12, "2026-01-02", at="093001")]
        sale = trade(3, "sell", 1, 11, "2026-01-02", at="093020")
        opened, closed = match_lots([], [sale] + buys, {}, {})
        self.assertEqual((opened[0].cost, closed[0].cost), (7, 12))
        with self.assertRaises(FeedError):
            match_lots([], [sale, buys[0]], {}, {})

    def test_verified_earlier_buy_can_precede_unpaired_sheet_buys(self):
        bought = trade(1, "buy", 1, 18, "2025-10-01")
        sold = trade(2, "sell", 1, 23, "2026-01-01")
        opened, closed = match_lots([original(1, 1, 20, "2025-12-01")], [bought, sold], {}, {})
        self.assertEqual(opened[0].cost, 20)
        self.assertEqual(closed[0].cost, 18)

    def test_missing_cost_never_turns_into_a_gain(self):
        opened, closed = match_lots([], [trade(3, "sell", .125, 8, "2026-01-09")],
                                    {"ABC": ".375"}, {})
        for row, amount in ((summarize(opened, quotes={"ABC": {"price": D(10)}})[0], 2.5),
                            (summarize(closed, sold=True)[0], 1)):
            self.assertEqual(row["value"], amount)
            for key in ("cost", "pnl", "rate"):
                self.assertIsNone(row[key])

    def test_options_use_contracts_and_keep_identical_fills(self):
        events = [trade(n, "buy", 2, 1.25, "2026-01-01", OPTION) for n in (1, 2)]
        events.append(trade(3, "sell", 3, 2, "2026-01-02", OPTION))
        opened, closed = match_lots([], events, {}, {})
        sold = summarize(closed, sold=True)[0]
        self.assertEqual((sold["qty"], sold["pnl"], sold["cost"]), (3, 225, 375))
        self.assertEqual(len(sold["lots"]), 2)
        row = summarize(opened, quotes={OPTION: {"price": D("1.75")}})[0]
        self.assertEqual((row["strike"], row["expiry"], row["ticker"]), (120, "2028-01-21", "ABC"))
        self.assertEqual((row["qty"], row["value"], row["pnl"]), (1, 175, 50))

    def test_sheet_price_average_is_not_weighted_but_pnl_is(self):
        rows = [original(1, 1, 15, "2025-01-01"), original(2, 3, 10, "2025-01-02")]
        opened, _ = match_lots(rows, [], {}, {})
        row = summarize(opened, frozen={1: D(20), 2: D(10)})[0]
        self.assertEqual((row["price"], row["value"], row["pnl"]), (15, 50, 5))
        self.assertIsNone(row["target"])
        self.assertIsNone(row["remaining"])
        for key in ("price", "value", "pnl", "rate"):
            self.assertIsNone(summarize(opened)[0][key])

    def test_bad_matches_are_not_priced(self):
        first = original(1, 1, 15, "2025-01-01")
        sale = original(1, 2, 20, "2025-01-03", "sell")
        for rows in ([sale], [first, sale], [first, first]):
            with self.assertRaises(FeedError):
                match_lots(rows, [], {}, {})

    def test_aac_excluded_both_ways_and_original_sort(self):
        rows = []
        for i, symbol in enumerate(("AAA", "BBB", "AAC"), 1):
            rows.extend([original(i, 1, 5 * i, "2025-01-01", symbol=symbol),
                         original(i, 1, 10, "2025-02-01", "sell", symbol),
                         original(i + 3, 1, 6 * i, "2025-03-01", symbol=symbol)])
        opened, closed = match_lots(rows, [], {}, {})
        self.assertEqual([r["symbol"] for r in summarize(opened)], ["BBB", "AAA"])
        self.assertEqual([r["pnl"] for r in summarize(closed, sold=True)], [0, 5])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for mod, args in ((sync, dict(SEED=root / "seed", STATE=root / "status")),
                          (store, dict(LATEST_DIR=root / "latest", BY_SYMBOL_DIR=root / "by",
                                       BROKER_LIVE=root / "live"))):
            ctx = patch.multiple(mod, **args)
            ctx.start()
            self.addCleanup(ctx.stop)
        history = [original(2, 2, 10, "2025-03-01"),
                   original(3, 1, 20, "2025-07-01"),
                   original(3, 1, 17, "2025-10-01", "sell")]
        fix = trade(1, "sell", .5, 7, "2025-09-02")
        verified = dict(account_hash="secret-account", asof="2025-10-01", executions=[fix],
                        opening_positions={"DEF": "0.1"}, statement_positions={"DEF": "0.1"})
        sync.put(sync.SEED, dict(cutoff="2025-10-01", rows=history, verified_history=verified))
        sync.put(store.LATEST_DIR / "trades_latest.json", dict(sync_version="v1", exported_at="2025-10-02"))
        sync.put(store.BY_SYMBOL_DIR / "ABC.json", dict(sync_version="v1", rows=[
            dict(history[0], raw={"实时价格": 12, "目标总价位": 40}),
            dict(history[1], raw={"卖出日期": "2025-10-01"}), history[2]]))
        now = datetime.now(timezone.utc)
        self.live = sync.build_live({"rows": history + [fix]}, [],
                                    [trade(2, "sell", 1, 12, "2026-01-02")],
                                    "2026-01-02", "secret-account", now)
        self.live.update(opening_positions=verified["opening_positions"], positions={"ABC": ".5", "DEF": ".1"})
        sync.put(store.BROKER_LIVE, self.live)
        sync.put(sync.STATE, {"status": "live"})
        self.prices = Mock(return_value=({"ABC": {"price": D(20)}}, False))

    def test_frozen_does_not_load_market_or_include_later_trades(self):
        book = load_report(True, self.prices)
        self.prices.assert_not_called()
        self.assertEqual(len(book["holding"]), 1)
        self.assertEqual(book["holding"][0]["value"], 24)
        self.assertEqual(book["sold"][0]["pnl"], -3)

    def test_reconciled_includes_prior_correction_and_opening(self):
        book = load_report(False, self.prices)
        self.prices.assert_called_once_with({"ABC", "DEF"})
        self.assertEqual(book["health"], "live")
        self.assertEqual(book["holding"][0]["qty"], .5)
        self.assertEqual(book["holding"][0]["remaining"], 5)
        self.assertEqual(book["holding"][1]["qty"], .1)
        self.assertEqual(book["sold"][0]["pnl"], -2.5)
        self.assertEqual(book["years"], ["2026", "2025"])
        self.assertEqual(load_report(False, self.prices, "2026")["sold"][0]["pnl"], 2)

    def test_failed_or_old_sync_is_visible(self):
        sync.put(sync.STATE, {"status": "mismatch", "reason": "secret"})
        self.assertEqual(load_report(False, self.prices)["health"], "delayed")
        sync.put(sync.STATE, {"status": "live"})
        old = datetime.now(timezone.utc) - timedelta(days=2)
        sync.put(store.BROKER_LIVE, dict(self.live, synced_at=old.isoformat()))
        self.assertEqual(load_report(False, self.prices)["health"], "delayed")

    def test_position_mismatch_stops_report_and_quotes(self):
        sync.put(store.BROKER_LIVE, dict(self.live, positions={}))
        with self.assertRaises(FeedError):
            load_report(False, self.prices)
        self.prices.assert_not_called()

    def test_missing_raw_metadata_cannot_overwrite_live_report(self):
        (store.BY_SYMBOL_DIR / "ABC.json").unlink()
        self.assertFalse(load_report(False, self.prices)["has_archive"])
        with self.assertRaises(FeedError):
            load_report(True, self.prices)

    @patch("trade_sync.broker_web.ConfigManager")
    def test_private_routes_and_field_allowlist(self, cfg):
        app = Flask("web")
        app.register_blueprint(portfolio)
        client = app.test_client()
        cfg.return_value.get_web_config.return_value = {"update_password": "pw"}
        auth = ("bool", "pw")
        for uri in ("/portfolio", "/portfolio/holding", "/portfolio/sold", "/portfolio/report"):
            self.assertEqual(client.get(uri).status_code, 401)
            self.assertEqual(client.get(uri, auth=("bool", "wrong")).status_code, 401)
            with patch("web.portfolio.cache.snapshot", self.prices):
                response = client.get(uri, auth=auth)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
            for field in ("secret-account", "execution_id", "private note", "account_hash", "raw"):
                if uri.endswith("report"):
                    self.assertNotIn(field, response.get_data(as_text=True))
        self.prices.reset_mock()
        data = client.get("/portfolio/report?view=sold&year=2026", auth=auth).get_json()
        self.assertEqual(data["rows"][0]["pnl"], 2)
        self.prices.assert_not_called()
        for args in ("year=abc", "view=invalid", "book=private"):
            self.assertEqual(client.get("/portfolio/report?" + args, auth=auth).status_code, 400)
        store.BROKER_LIVE.unlink()
        self.assertEqual(client.get("/portfolio/report?book=archive").status_code, 401)
        self.assertEqual(client.get("/portfolio/report", auth=auth).status_code, 503)
        self.assertEqual(client.get("/portfolio/report?book=archive", auth=auth).status_code, 200)


class LabLinksTest(unittest.TestCase):
    def test_both_labs_link_directly_to_each_report_in_a_new_tab(self):
        from web.app import app

        client = app.test_client()
        for lab in ("/strategy-lab", "/strategy-lab/parameter-lab"):
            with self.subTest(lab=lab):
                response = client.get(lab)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                for report in ("holding", "sold"):
                    href = f'/portfolio/{report}'
                    self.assertEqual(html.count(f'href="{href}" target="_blank" rel="noopener"'), 1)
                    self.assertEqual(client.get(href).status_code, 401)


class PriceTests(unittest.TestCase):
    @patch("drawdown.generate_drawdown_report.build_longbridge_quote_context")
    def test_stock_quote_batch_keeps_exchange_time_and_only_requested_symbols(self, build):
        from types import SimpleNamespace
        ts = datetime(2026, 7, 10, 17, 32, tzinfo=timezone.utc)
        build.return_value.quote.return_value = [
            SimpleNamespace(symbol=s, last_done=11.75, timestamp=ts) for s in ("ABC.US", "OTHER.US")]
        data = list(quotes._stocks(["ABC", "DEF"]))
        build.return_value.quote.assert_called_once_with(["ABC.US", "DEF.US"])
        self.assertEqual(data, [("ABC", D("11.75"), "2026-07-10T13:32:00-04:00")])

    def test_errors_negative_and_zero_stay_unpriced(self):
        cache = quotes.QuoteCache()

        def failing(symbols):
            yield "GHI", D(0), "today"
            yield "DEF", D(-10), "today"
            yield "ABC", D(10), "today"
            raise OSError("secret")

        symbols = {"ABC", "DEF", "GHI"}
        cache._refresh("stocks", symbols, failing, 60)
        snapshot, pending = cache.snapshot(symbols)
        self.assertEqual(list(snapshot), ["ABC"])
        self.assertFalse(pending)

    def test_concurrent_viewers_share_one_fetch(self):
        cache = quotes.QuoteCache()
        gate, done = Event(), Event()

        def slow(symbols):
            gate.wait(2)
            yield "ABC", D(12), "today"
            done.set()

        with patch.object(quotes, "_stocks", side_effect=slow) as provider:
            try:
                for _ in range(3):
                    self.assertTrue(cache.snapshot({"ABC"})[1])
            finally:
                gate.set()
            self.assertTrue(done.wait(2))
            self.assertEqual(cache.snapshot({"ABC"})[0]["ABC"]["price"], 12)
            provider.assert_called_once()

    @patch("trade_sync.portfolio_quotes.ConfigManager")
    @patch("option_quote.OptionQuoteService")
    def test_option_daily_price_and_missing_contract(self, service, cfg):
        cfg.return_value.get_polygon_config.return_value = {"api_key": "sample"}
        service.return_value.get_option_quote.side_effect = [TimeoutError(),
                                                            {"close": 2.1, "timestamp": 1798131600000}]
        result = list(quotes._options(["BAD", OPTION]))
        self.assertEqual(result, [(OPTION, D("2.1"), "2026-12-24")])


if __name__ == "__main__":
    unittest.main()
