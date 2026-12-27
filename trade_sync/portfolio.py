"""Read-only Holding and Sold reports from the reconciled execution ledger."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from trade_sync import broker_sync as sync, store
from trade_sync.broker_feeds import FeedError, OPTION, number, symbol_code

ZERO = Decimal(0)
EPSILON = Decimal("0.000001")  # Same quantity tolerance as broker_sync.reconcile.


@dataclass
class Lot:
    symbol: str
    qty: Decimal
    cost: Decimal | None
    bought: str | None
    price: Decimal | None
    broker: str
    row: int | None = None
    target: Decimal | None = None
    sold: str | None = None
    proceeds: Decimal | None = None
    sell_price: Decimal | None = None
    seller: str | None = None

    def close(self, quantity, sale):
        """Split a partial close, conserving basis and the original row's target."""
        fraction = quantity / self.qty
        basis = self.cost * fraction if self.cost is not None else None
        target = self.target * fraction if self.target is not None else None
        self.qty -= quantity
        if basis is not None:
            self.cost -= basis
        if target is not None:
            self.target -= target
        return replace(self, qty=quantity, cost=basis, target=target, sold=sale["trade_date"],
                       seller=sale.get("broker", "sheet"), sell_price=number(sale["price"]),
                       proceeds=number(sale["amount"]) * quantity / number(sale["shares"]))


def _buy(row, targets):
    return Lot(row["symbol"], number(row["shares"]), number(row["amount"]),
               row["trade_date"], number(row["price"]), row.get("broker", "sheet"),
               row.get("source_row_index"), targets.get(row.get("source_row_index")))


def match_lots(legacy, executions, opening, targets):
    """Reserve historical same-row matches before FIFO on unpaired inventory."""
    buys, sales = {}, {}
    for row in legacy:
        key = row["source_row_index"]
        dest = buys if row["side"] == "buy" else sales
        if key is None or key in dest or row["side"] not in ("buy", "sell"):
            raise FeedError("历史行号重复或缺失")
        dest[key] = row
    if not sales.keys() <= buys.keys():
        raise FeedError("历史卖出记录缺少对应买入")

    pending = defaultdict(list)
    closed = []
    for symbol, qty in opening.items():
        # This is a position only. Never create a purchase date or a zero cost.
        pending[symbol].append(Lot(symbol, number(qty), None, None, None, "opening"))
    for key, row in buys.items():
        lot = _buy(row, targets)
        if key in sales:
            sale = sales[key]
            qty = number(sale["shares"])
            if (sale["symbol"] != lot.symbol or sale["trade_date"] < lot.bought
                    or not ZERO < qty <= lot.qty):
                raise FeedError("历史买卖记录无法配对")
            closed.append(lot.close(qty, sale))
        if lot.qty:
            pending[lot.symbol].append(lot)
    # Legacy lots have no account tag. An identified buy from the other
    # broker must never be used to determine the cost of this sale.
    for row in sorted(executions, key=lambda r: (r["trade_date"], r.get("execution_time", ""))):
        lots = pending[row["symbol"]]
        if row["side"] == "buy":
            lots.append(_buy(row, {}))
            continue
        # A verified execution can predate some of the unpaired sheet rows.
        # The stable sort preserves intraday execution order on broker lots.
        lots.sort(key=lambda lot: (lot.bought or "", lot.row or 0))
        remaining = number(row["shares"])
        for lot in lots:
            if not remaining:
                break
            if not lot.qty or (lot.bought and lot.bought > row["trade_date"]):
                continue
            origin = "ibkr" if lot.broker == "opening" else lot.broker
            if origin not in ("sheet", row["broker"]):
                continue
            qty = min(lot.qty, remaining)
            closed.append(lot.close(qty, row))
            remaining -= qty
        if remaining > EPSILON:
            raise FeedError("卖出数量超过可配对持仓")
    return [lot for lots in pending.values() for lot in lots if lot.qty], closed


def _sheet_columns(seed):
    """Read only the two extra columns stripped from the frozen broker baseline."""
    meta = sync.get(store.LATEST_DIR / "trades_latest.json")
    targets, prices = {}, {}
    buys = {r["source_row_index"]: r for r in seed["rows"] if r["side"] == "buy"}
    matched = set()
    for symbol in {r["symbol"] for r in buys.values()}:
        if symbol_code(symbol) != symbol:
            raise FeedError("历史代码无效")
        snapshot = sync.get(store.BY_SYMBOL_DIR / (symbol + ".json"))
        if snapshot["sync_version"] != meta["sync_version"]:
            raise FeedError("历史快照不一致")
        for row in snapshot["rows"]:
            if row["side"] != "buy":
                continue
            index = row["source_row_index"]
            original = buys.get(index)
            if not original or any(original[k] != row[k] for k in ("symbol", "trade_date", "amount", "price")):
                raise FeedError("历史快照与迁移记录不一致")
            matched.add(index)
            raw = row.get("raw", {})
            if raw.get("目标总价位") not in (None, ""):
                targets[index] = number(raw["目标总价位"])
            if not raw.get("卖出日期") and raw.get("实时价格") not in (None, ""):
                try:
                    price = number(raw["实时价格"])
                except FeedError:
                    continue
                if price > 0:
                    prices[index] = price
    if matched != buys.keys():
        raise FeedError("历史快照缺少记录")
    return targets, prices, meta.get("exported_at") or meta["saved_at"]


def _instrument(symbol):
    if symbol_code(symbol) != symbol:
        raise FeedError("持仓代码无效")
    opt = OPTION.fullmatch(symbol.removesuffix(".US"))
    if not opt:
        return {"symbol": symbol, "ticker": symbol, "multiplier": 1}
    return {"symbol": symbol, "ticker": opt[1], "multiplier": 100, "right": opt[3],
            "strike": float(number(opt[4]) / 1000),
            "expiry": datetime.strptime("20" + opt[2], "%Y%m%d").date().isoformat()}


def _num(value):
    return float(value) if value is not None else None


def _detail(lot, value):
    return dict(qty=_num(lot.qty), bought=lot.bought, broker=lot.broker, row=lot.row,
                price=_num(lot.price), cost=_num(lot.cost), sold=lot.sold, seller=lot.seller,
                sell_price=_num(lot.sell_price), value=_num(value), target=_num(lot.target),
                pnl=_num(value - lot.cost if value is not None and lot.cost is not None else None))


def summarize(lots, *, sold=False, quotes=None, frozen=None):
    """Return only report fields. No account identifiers, notes or raw responses."""
    groups = defaultdict(list)
    for lot in lots:
        if lot.symbol != "AAC":  # Excluded by both original QUERY formulas.
            groups[lot.symbol].append(lot)
    result = []
    for symbol, items in groups.items():
        row = _instrument(symbol)
        items.sort(key=lambda lot: lot.sold or lot.bought or "", reverse=True)
        quote = (quotes or {}).get(symbol, {})
        if sold:
            values = [lot.proceeds for lot in items]
            price = None
        else:
            if frozen is not None:
                # The sheet uses AVG(M) for price but SUM(K) for individual lot P/L.
                marks = [frozen.get(lot.row) for lot in items]
                price = sum(marks) / len(marks) if None not in marks else None
            else:
                price = quote.get("price")
                marks = [price] * len(items)
            values = [p * lot.qty * row["multiplier"] if p is not None else None
                      for p, lot in zip(marks, items)]
        qty = sum(lot.qty for lot in items)
        cost = sum(lot.cost for lot in items) if all(lot.cost is not None for lot in items) else None
        value = sum(values) if None not in values else None
        pnl = value - cost if cost is not None and value is not None else None
        targets = [lot.target for lot in items if lot.target is not None]
        target = sum(targets) if targets and not sold else None
        row.update(qty=_num(qty), cost=_num(cost), value=_num(value), price=_num(price),
                   pnl=_num(pnl), rate=_num(pnl / cost if pnl is not None and cost else None),
                   target=_num(target), remaining=_num(target - cost if target is not None and cost is not None else None),
                   asof=quote.get("asof"), last_sale=items[0].sold,
                   lots=[_detail(lot, v) for lot, v in zip(items, values)])
        result.append(row)
    key = "pnl" if sold else "cost"
    return sorted(result, key=lambda r: (r[key] is None, (r[key] or 0) * (1 if sold else -1), r["symbol"]))


def load_report(archive, quote_loader, year=None):
    seed = sync.get(sync.SEED)
    targets, frozen, exported = {}, {}, None
    try:
        targets, frozen, exported = _sheet_columns(seed)
    except (OSError, ValueError, KeyError, FeedError):
        if archive:
            raise FeedError("原表快照缺失或版本不一致") from None

    executions, opening, live, health = [], {}, {}, "archive"
    if not archive:
        live = sync.get(store.BROKER_LIVE)
        base, opening = sync.migration_inputs(seed, live["account_hash"])
        executions = base[len(seed["rows"]):] + live["ib_rows"] + live["lb_rows"]
        if live.get("opening_positions", {}) != opening:
            raise FeedError("期初持仓与已核对快照不一致")
        try:
            state = sync.get(sync.STATE)
            health = "live" if state.get("status") == "live" else "delayed"
        except (OSError, ValueError):
            health = "delayed"
        age = datetime.now(timezone.utc) - datetime.fromisoformat(live["synced_at"])
        if not timedelta(0) <= age <= timedelta(hours=13):
            health = "delayed"
    opened, closed = match_lots(seed["rows"], executions, opening, targets)
    quotes, pending = {}, False
    if not archive:
        actual = defaultdict(Decimal)
        for lot in opened:
            actual[lot.symbol] += lot.qty
        expected = live["positions"]
        for symbol in set(actual) | set(expected):
            if abs(actual[symbol] - number(expected.get(symbol, 0))) > EPSILON:
                raise FeedError("报表持仓与已核对快照不一致")
        quotes, pending = quote_loader({s for s in actual if actual[s] and s != "AAC"})
    years = sorted({lot.sold[:4] for lot in closed if lot.symbol != "AAC"}, reverse=True)
    if year:
        closed = [lot for lot in closed if lot.sold[:4] == year]
    return dict(holding=summarize(opened, quotes=quotes, frozen=frozen if archive else None),
                sold=summarize(closed, sold=True), years=years, cutoff=seed["cutoff"],
                asof=exported if archive else live["synced_at"], ib_end=live.get("ib_end"),
                health=health, quotes_pending=pending, has_archive=bool(exported))
