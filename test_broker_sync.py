"""Offline tests with synthetic reports. No live account or e-mail access."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from trade_sync import store
from trade_sync import broker_sync as sync
from trade_sync import broker_feeds as feeds
from trade_sync.broker_feeds import FeedError
from trade_sync.broker_web import install_broker_guard

NOW = datetime(2026, 11, 18, 16, tzinfo=timezone.utc)
TEST_CONFIG = {"token": "secret-test-token", "activity": "10", "confirm": "20"}
SYM = "ABC280121C00120000.US"
STK = 'assetCategory="STK" symbol="ABC" currency="USD"'
OPT = ('assetCategory="OPT" symbol="ABC   280121C00120000" currency="USD" '
       'underlyingSymbol="ABC" expiry="20280121" putCall="C" strike="120" multiplier="100"')
TR = (f'<Trade {STK} levelOfDetail="EXECUTION" tradeDate="20261024" tradePrice="10.1" '
      'quantity="1.5" buySell="BUY" ibExecID="F1" dateTime="20261024;142034"/>')
POS = f'<OpenPosition {STK} levelOfDetail="SUMMARY" reportDate="20261117" position="2.5"/>'
TC = (f'<TradeConfirm {OPT} tradeDate="20261118" price="2.75" quantity="1" '
      'buySell="BUY" execID="F2"/>')


def report(section, start="20260101", end="20261117", acct="test"):
    return ET.fromstring(f'<FlexQueryResponse><FlexStatements><FlexStatement accountId="{acct}" '
                         f'fromDate="{start}" toDate="{end}">{section}</FlexStatement>'
                         '</FlexStatements></FlexQueryResponse>')


def activity(rows=TR, pos=POS, **kw):
    return report(f"<Trades>{rows}</Trades><OpenPositions>{pos}</OpenPositions>", **kw)


def confirms(rows=TC, start="20261112", acct="test"):
    return report(f"<TradeConfirms>{rows}</TradeConfirms>", start, "20261118", acct)


def option(broker="longbridge", execution="L1"):
    return feeds.fill(broker, execution, SYM, NOW.date(), "buy", "1", "2.75")


class FeedsTest(unittest.TestCase):
    def test_statement_opening_and_missing_execution(self):
        row = feeds.fill("ibkr", "A", "XYZ", date(2026, 8, 1), "sell", "2", "4")
        original = feeds.fill("longbridge", "L", "XYZ", date(2026, 7, 2), "buy", "2", "3")
        reviewed = dict(account_hash="acct", asof="2026-08-04", executions=[row],
                        opening_positions={"ABC": "0.5"}, statement_positions={"ABC": "0.5"})
        seed = {"rows": [original], "cutoff": "2026-08-04", "verified_history": reviewed}
        rows, opening = sync.migration_inputs(seed, "acct")
        self.assertEqual(len(seed["rows"]), 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sync.reconcile(rows, {}, {"ABC": 0.5}, opening), {})
        self.assertIn("ABC", sync.reconcile(rows, {}, {"ABC": 0.4}, opening))
        self.assertNotIn("ABC", sync.build_live({"rows": rows}, [], [], "", "", NOW)["by_symbol"])
        with self.assertRaises(FeedError):
            sync.migration_inputs(seed, "other")
        seed["rows"].append(row)
        with self.assertRaises(FeedError):
            sync.migration_inputs(seed, "acct")

    @patch("requests.get")
    def test_dns_fallback_does_not_send_flex_parameters(self, get):
        get.return_value.json.return_value = {"Answer": [
            {"type": 1, "data": "127.0.0.1"}, {"type": 1, "data": "23.210.7.56"}]}
        self.assertEqual(feeds.addresses(True), ["23.210.7.56"])
        for call in get.call_args_list:
            self.assertEqual(set(call.kwargs["params"]), {"name", "type"})
        self.assertEqual(feeds._FlexConnection("23.210.7.56").host, feeds.FLEX_HOST)

    def test_canonical_option(self):
        self.assertEqual(feeds.symbol_code("ABC280121C120000.US"), SYM)
        self.assertEqual(feeds.symbol_code("ABC.US"), "ABC")
        self.assertEqual(feeds.symbol_code("ABC    280121C00120000"), SYM)
        self.assertEqual(feeds.ib_symbol(ET.fromstring(f"<p {OPT}/>").attrib), SYM)
        self.assertEqual(option()["amount"], 275)

    def test_reject_bad_inputs(self):
        for symbol in ["../ABC", "ABC260230C120000.US", "", "ABC123.US"]:
            with self.assertRaises(FeedError):
                feeds.symbol_code(symbol)
        for value in ["NaN", "inf", "", None]:
            with self.assertRaises(FeedError):
                feeds.number(value)
        with self.assertRaises(FeedError):
            feeds.parse_flex(confirms(TC.replace('multiplier="100"', 'multiplier="10"')), False)

    def test_multiple_fills_and_duplicate_ids(self):
        _, _, _, rows, pos = feeds.parse_flex(activity(TR + TR + TR.replace("F1", "F3")), True)
        self.assertEqual(pos, {"ABC": Decimal("2.5")})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["execution_time"], "142034")
        with self.assertRaises(FeedError):
            feeds.parse_flex(activity(TR + TR.replace("10.1", "10.2")), True)

    def test_missing_sections_dates_accounts(self):
        with self.assertRaises(FeedError):
            feeds.parse_flex(report("<Trades/>"), True)
        with self.assertRaises(FeedError):
            feeds.parse_flex(activity(pos=POS.replace("20261117", "20261116")), True)
        with self.assertRaises(FeedError):
            feeds.parse_flex(report("<TradeConfirms/>", acct=""), False)

    def test_confirmation_sell(self):
        xml = confirms(TC.replace('quantity="1"', 'quantity="-2"').replace("BUY", "SELL"))
        row = feeds.parse_flex(xml, False)[3][0]
        self.assertEqual((row["shares"], row["side"], row["amount"]), (2, "sell", 550))

    @patch("trade_sync.broker_feeds.time.sleep")
    @patch("trade_sync.broker_feeds.flex_get")
    def test_poll(self, fetch, sleep):
        fetch.side_effect = [
            ET.fromstring("<R><Status>Success</Status><ReferenceCode>ref</ReferenceCode></R>"),
            ET.fromstring("<R><ErrorCode>1019</ErrorCode></R>"), activity()]
        self.assertEqual(feeds.fetch_flex([], "test", 1, 365).tag, "FlexQueryResponse")
        self.assertEqual(fetch.call_args.args[2]["q"], "ref")
        self.assertEqual(sleep.call_count, 2)

    @patch("trade_sync.broker_feeds.time.sleep")
    def test_longbridge_timezone_overlap_window(self, sleep):
        t = SimpleNamespace(symbol="ABC280121C120000.US", trade_id="a", side="OrderSide.Buy",
                            trade_done_at=datetime(2026, 11, 18, 0, 10, tzinfo=timezone.utc),
                            quantity=1, price=2.75)
        ctx = Mock()
        ctx.history_executions.return_value = [t]
        ctx.today_executions.return_value = [t]
        ctx.stock_positions.return_value.channels = [SimpleNamespace(positions=[t])]
        with patch("longbridge.openapi.TradeContext", return_value=ctx), \
             patch("longbridge.openapi.OAuthBuilder"), patch("longbridge.openapi.Config"):
            events, pos = feeds.read_longbridge("id", date(2026, 8, 1), NOW)
        self.assertEqual(ctx.history_executions.call_count, 2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["trade_date"], "2026-11-17")
        self.assertEqual(pos[SYM], 1)

    def test_consolidation(self):
        a, b = option(), option("ibkr", "L1")
        live = sync.build_live({"rows": []}, [a], [b], "2026-11-17", "test", NOW)
        lots = live["by_symbol"][SYM]["rows"]
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["shares"], 2)
        self.assertEqual(lots[0]["amount"], 550)
        self.assertEqual(live["lb_rows"][0]["shares"], 1)
        self.assertEqual(sync.reconcile([a, b], {SYM: 1}, {SYM: 1}), {})


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.root = root
        for mod, kwargs in (
            (store, dict(ROOT_DIR=root, LATEST_DIR=root / "latest", BY_SYMBOL_DIR=root / "by",
                         BROKER_LIVE=root / "live.json")),
            (sync, dict(DIR=root, STATE=root / "status.json", SEED=root / "baseline.json",
                        CHECK=root / "check.json", CREDENTIALS=root / "creds",
                        ACTIVITY=root / "activity.json"))):
            p = patch.multiple(mod, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        sync.put(root / "config/config.yaml", {"longbridge": {"oauth_client_id": "test"}})
        self.legacy("ABC", 1)
        sync.put(sync.SEED, sync.read_baseline())

    def legacy(self, code, qty):
        rows = [dict(symbol=code, longbridge_symbol=code if "." in code else code + ".US",
                     trade_date="2026-10-22", side="buy", shares=qty, price=12, amount=qty * 12)]
        sync.put(store.BY_SYMBOL_DIR / (code + ".json"), dict(sync_version="v1", rows=rows))
        sync.put(store.LATEST_DIR / "trades_latest.json",
                 dict(symbols=[code], normalized_rows=1, sync_version="v1"))

    def test_legacy_contract_unit(self):
        self.legacy(SYM, 100)
        baseline = sync.read_baseline()
        self.assertEqual(baseline["rows"][0]["shares"], 1)
        self.assertEqual(sync.get(store.BY_SYMBOL_DIR / (SYM + ".json"))["rows"][0]["shares"], 100)
        self.legacy(SYM, 2)
        with self.assertRaises(FeedError):
            sync.read_baseline()

    @patch.object(sync, "read_longbridge", return_value=([option()], {SYM: 1}))
    def test_waiting_never_activates(self, lb):
        self.assertEqual(sync.synchronize(NOW)["status"], "waiting_for_ibkr")
        self.assertFalse(store.BROKER_LIVE.exists())

    @patch.object(sync, "addresses", return_value=[])
    @patch.object(sync, "fetch_flex")
    @patch.object(sync, "read_longbridge", return_value=([option()], {SYM: 1}))
    def test_activation_and_repeat(self, lb, fetch, addresses):
        fetch.side_effect = [activity(), confirms(), confirms(), confirms("")]
        result = sync.synchronize(NOW, TEST_CONFIG)
        self.assertEqual(result["status"], "live")
        self.assertEqual(sync.CREDENTIALS.stat().st_mode & 0o777, 0o600)
        self.assertEqual(store.list_synced_symbols(), ["ABC", SYM])
        self.assertEqual(store.load_symbol_snapshot("ABC.US")["trade_count"], 2)
        self.assertEqual(store.load_symbol_snapshot(SYM)["rows"][0]["shares"], 2)
        self.assertNotIn(TEST_CONFIG["token"], store.BROKER_LIVE.read_text())
        self.assertEqual(sync.synchronize(NOW)["status"], "live")
        self.assertEqual(store.load_symbol_snapshot("ABC")["trade_count"], 2)
        old = store.BROKER_LIVE.read_bytes()
        lb.return_value = ([], {SYM: 1})
        self.assertEqual(sync.synchronize(NOW)["status"], "mismatch")
        self.assertEqual(old, store.BROKER_LIVE.read_bytes())

    @patch.object(sync, "addresses", return_value=[])
    @patch.object(sync, "fetch_flex")
    def test_account_and_date_gaps(self, fetch, addresses):
        for first, second in [(activity(), confirms(acct="different")),
                              (activity(), confirms(start="20261119")),
                              (activity(start="20261103", rows=""), confirms())]:
            fetch.side_effect = [first, second]
            with self.assertRaises(FeedError):
                sync.read_ibkr(TEST_CONFIG, date(2026, 10, 23), NOW, {}, True)

    @patch.object(sync, "addresses", return_value=[])
    @patch.object(sync, "fetch_flex")
    def test_settlement_replaces_confirmations(self, fetch, addresses):
        fetch.side_effect = [activity(), confirms(TC.replace("20261118", "20261117"))]
        events, pos, *_ = sync.read_ibkr(TEST_CONFIG, date(2026, 10, 23), NOW, {})
        self.assertEqual(len(events), 1)
        self.assertEqual(pos, {"ABC": Decimal("2.5")})

    def test_stale_fails_closed(self):
        sync.require_fresh_snapshot()
        sync.put(sync.STATE, {"status": "live"})
        sync.put(store.BROKER_LIVE, {"synced_at": datetime.now(timezone.utc).isoformat()})
        sync.require_fresh_snapshot()
        sync.put(sync.STATE, {"status": "mismatch"})
        with self.assertRaises(FeedError):
            sync.require_fresh_snapshot()
        sync.put(sync.STATE, {"status": "live"})
        stale = datetime.now(timezone.utc) - timedelta(minutes=30)
        sync.put(store.BROKER_LIVE, {"synced_at": stale.isoformat()})
        with self.assertRaises(FeedError):
            sync.require_fresh_snapshot()

    def test_errors_redacted(self):
        with patch.object(sync, "synchronize", side_effect=RuntimeError("very-secret")):
            self.assertEqual(sync.run_sync()["status"], "error")
        self.assertNotIn("very-secret", sync.STATE.read_text())

    def test_web_boundary(self):
        from flask import Flask
        app = Flask(__name__)
        @app.post("/api/trade-sync")
        def api_trade_sync():
            return "OK"

        @app.get("/drawdown/ABC")
        def chart():
            return "chart"

        install_broker_guard(app)
        client = app.test_client()
        self.assertEqual(client.post("/api/trade-sync").status_code, 200)
        self.assertEqual(client.get("/drawdown/ABC").status_code, 200)
        sync.put(store.BROKER_LIVE, {})
        self.assertEqual(client.post("/api/trade-sync").status_code, 403)
        with patch("trade_sync.broker_web.ConfigManager") as cm:
            cm.return_value.get_web_config.return_value = {"update_password": "pw"}
            self.assertEqual(client.get("/drawdown/ABC").status_code, 401)
            self.assertEqual(client.get("/drawdown/ABC", auth=("bool","pw")).status_code, 200)
            self.assertEqual(client.get("/drawdown/ABC", auth=("bool","bad")).status_code, 401)


if __name__ == "__main__":
    unittest.main()
