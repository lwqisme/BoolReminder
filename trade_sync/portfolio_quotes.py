"""Bounded on-demand quote refresh. Reading the ledger never waits for a feed."""

from datetime import datetime
from threading import Lock, Thread
from time import monotonic

from config.config_manager import ConfigManager
from trade_sync.broker_feeds import NY, number, symbol_code


def _stocks(symbols):
    from drawdown.generate_drawdown_report import build_longbridge_quote_context

    ctx = build_longbridge_quote_context()
    for item in ctx.quote([s + ".US" for s in symbols]):
        symbol = symbol_code(item.symbol)
        if symbol in symbols and item.timestamp:
            # SDK naive timestamps are in the container's local timezone.
            yield symbol, number(item.last_done), item.timestamp.astimezone(NY).isoformat()


def _options(symbols):
    from option_quote import OptionQuoteService

    key = ConfigManager().get_polygon_config().get("api_key")
    if not key:
        return
    service = OptionQuoteService(key)
    for symbol in symbols:
        try:
            quote = service.get_option_quote(symbol)
            if quote and quote.get("timestamp"):
                asof = datetime.fromtimestamp(quote["timestamp"] / 1000, NY).date().isoformat()
                yield symbol, number(quote["close"]), asof
        except Exception:
            # An unavailable contract must not hide the rest of the book.
            # Provider exceptions may contain query strings with credentials.
            continue


class QuoteCache:
    def __init__(self):
        self.lock = Lock()
        self.entries = {}
        self.busy = set()

    def snapshot(self, symbols):
        # Only symbols from the authenticated, reconciled snapshot reach here.
        stocks = sorted(s for s in symbols if not s.endswith(".US"))
        options = sorted(symbols.difference(stocks))
        now = monotonic()
        with self.lock:
            self.entries = {s: e for s, e in self.entries.items() if e[0] > now}
            for kind, group, provider, ttl in (("stocks", stocks, _stocks, 60),
                                                ("options", options, _options, 1800)):
                missing = [s for s in group if s not in self.entries]
                if missing and kind not in self.busy:
                    self.busy.add(kind)
                    Thread(target=self._refresh, args=(kind, missing, provider, ttl), daemon=True).start()
            return ({s: q for s, (_, q) in self.entries.items() if s in symbols and q},
                    any(s not in self.entries for s in symbols))

    def _refresh(self, kind, symbols, provider, ttl):
        try:
            for symbol, price, asof in provider(symbols):
                if symbol in symbols and price > 0:
                    with self.lock:
                        self.entries[symbol] = (monotonic() + ttl, dict(price=price, asof=asof))
        except Exception:
            # The UI marks missing quotes explicitly; never replace one with zero.
            pass
        finally:
            with self.lock:
                for symbol in symbols:
                    self.entries.setdefault(symbol, (monotonic() + 60, None))
                self.busy.discard(kind)


cache = QuoteCache()
