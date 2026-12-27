"""Read-only broker feeds for US stocks and standard US equity options."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from http.client import HTTPSConnection
from ipaddress import IPv4Address
import re
import socket
import ssl
import time
from urllib.parse import urlencode
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from trade_sync.normalize import normalize_trade_rows

NY = ZoneInfo("America/New_York")
FLEX_HOST = "ndcdyn.interactivebrokers.com"
OPTION = re.compile(r"([A-Z]+)(\d{6})([CP])(\d{1,8})")


class FeedError(Exception):
    """Only safe messages with no account data or credentials."""


def day(value):
    try:
        return datetime.strptime(str(value)[:10].replace("-", ""), "%Y%m%d").date()
    except ValueError:
        raise FeedError("报表日期缺失或格式有误，请选择 yyyyMMdd") from None


def number(value):
    try:
        d = Decimal(str(value).replace(",", ""))
        if d.is_finite() and abs(d) < Decimal("1e15"):
            return d
    except InvalidOperation:
        pass
    raise FeedError("成交或持仓数字无效")


def symbol_code(value):
    code = str(value).strip().upper().removesuffix(".US").replace(" ", "")
    m = OPTION.fullmatch(code)
    if m:
        day("20" + m[2])
        if int(m[4]) > 0:
            return f"{m[1]}{m[2]}{m[3]}{m[4].zfill(8)}.US"
    elif re.fullmatch(r"[A-Z]{1,10}", code):
        return code
    raise FeedError("有不支持的股票代码或非标准期权合约，已暂停切换")


def fill(broker, execution, symbol, traded, side, quantity, price, clock=""):
    qty, px = number(quantity), number(price)
    if not execution or side not in ("buy", "sell") or qty <= 0 or px <= 0:
        raise FeedError("成交缺少唯一编号、方向、数量或价格")
    if symbol.endswith(".US") and qty != int(qty):
        raise FeedError("期权合约数量无效")
    # Keep option prices per share, quantities in contracts, cash at 100x.
    row = dict(symbol=symbol, side=side, trade_date=traded.isoformat(), market="US",
               shares=float(qty), price=float(px),
               amount=float(qty * px * (100 if symbol.endswith(".US") else 1)))
    event = normalize_trade_rows([row])[0]
    event.update(broker=broker, execution_id=str(execution), execution_time=clock)
    return event


def unique(rows):
    seen = {}
    for row in rows:
        key = row["broker"], row["execution_id"]
        if key in seen and seen[key] != row:
            raise FeedError("同一成交编号的内容冲突，请核对券商更正记录")
        seen[key] = row
    return list(seen.values())


def read_longbridge(client_id, start, now):
    from longbridge.openapi import Config, OAuthBuilder, TradeContext

    def expired(_url):
        raise FeedError("长桥授权已失效，请重新授权")

    ctx = TradeContext(Config.from_oauth(OAuthBuilder(client_id).build(expired)))
    # The installed SDK takes/returns naive datetimes in the runtime's local zone.
    cursor = datetime.combine(start - timedelta(days=1), datetime.min.time(), NY)
    end = now.astimezone(NY)
    trades = []
    while cursor < end:
        until = min(cursor + timedelta(days=85), end)
        batch = ctx.history_executions(start_at=cursor.astimezone().replace(tzinfo=None),
                                       end_at=until.astimezone().replace(tzinfo=None))
        if len(batch) >= 1000:
            raise FeedError("长桥历史成交达到单次查询上限")
        trades.extend(batch)
        cursor = until
        time.sleep(0.1)
    today = ctx.today_executions()
    if len(today) >= 1000:
        raise FeedError("长桥当日成交达到单次查询上限")
    events = []
    for t in trades + today:
        if not t.symbol.endswith(".US"):
            continue
        at = t.trade_done_at.astimezone(NY)
        if at.date() >= start:
            events.append(fill("longbridge", t.trade_id, symbol_code(t.symbol), at.date(),
                               str(t.side).split(".")[-1].lower(), t.quantity, t.price,
                               at.strftime("%H%M%S")))
    positions = defaultdict(Decimal)
    time.sleep(0.1)
    channels = ctx.stock_positions().channels
    if not channels:
        raise FeedError("长桥未返回任何账户通道")
    for channel in channels:
        for p in channel.positions:
            if p.symbol.endswith(".US"):
                positions[symbol_code(p.symbol)] += number(p.quantity)
    return unique(events), dict(positions)


class _FlexConnection(HTTPSConnection):
    """Only override address selection. TLS always checks the official hostname."""

    def __init__(self, address):
        super().__init__(FLEX_HOST, timeout=12, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        with socket.create_connection((self.address, 443), timeout=6) as sock:
            self.sock = self._context.wrap_socket(sock, server_hostname=FLEX_HOST)
        self.sock.settimeout(self.timeout)


def addresses(doh):
    if doh:
        # tct-sh can receive wrong answers from the system resolver. The DNS
        # service gets only the public hostname. No Flex parameters go to it.
        import requests
        # Resolve the provider's CDN alias as well. A single incorrect A record
        # should not take the whole job down. The URL, Host, SNI and certificate
        # verification always use FLEX_HOST, including on fallback.
        public = []
        for hostname in ("www.interactivebrokers.com.edgekey.net", FLEX_HOST):
            try:
                res = requests.get("https://doh.pub/dns-query", params={"name": hostname, "type": "A"},
                                   headers={"Accept": "application/dns-json"}, timeout=6,
                                   allow_redirects=False)
                res.raise_for_status()
                ips = [IPv4Address(a["data"]) for a in res.json()["Answer"] if a["type"] == 1]
                public += [str(ip) for ip in ips if ip.is_global and not ip.is_multicast][:3]
            except (requests.RequestException, ValueError, KeyError, TypeError):
                continue
        if public:
            return list(dict.fromkeys(public))
    return [FLEX_HOST]


def flex_get(servers, endpoint, params):
    for addr in servers:
        conn = _FlexConnection(addr)
        try:
            conn.request("GET", "/AccountManagement/FlexWebService/" + endpoint + "?" +
                         urlencode(params), headers={"User-Agent": "BoolReminder/1.0"})
            res = conn.getresponse()
            if res.status != 200:
                raise FeedError(f"IBKR Flex HTTP {res.status}")
            body = res.read(20_000_001)
            if len(body) > 20_000_000 or b"<!DOCTYPE" in body.upper():
                raise FeedError("IBKR 报表过大或格式异常")
            return ET.fromstring(body)
        except ET.ParseError:
            raise FeedError("IBKR 没有返回 XML，请检查 Flex Query 的格式") from None
        except OSError:
            continue
        finally:
            conn.close()
    raise FeedError("IBKR HTTPS 连接失败")


def fetch_flex(servers, token, query, period):
    params = dict(t=token, v="3", q=query, p=period)
    root = flex_get(servers, "SendRequest", params)
    ref = root.findtext("ReferenceCode")
    if root.findtext("Status") == "Success" and ref:
        for delay in (2, 3, 5, 8, 12, 15):
            time.sleep(delay)
            root = flex_get(servers, "GetStatement", dict(t=token, v="3", q=ref))
            if root.tag == "FlexQueryResponse":
                return root
            if root.findtext("ErrorCode") not in ("1019", "1021"):
                break
    code = root.findtext("ErrorCode") or ""
    raise FeedError("IBKR Flex 请求未完成，错误码 " + (code if code.isdigit() else "未知"))


def ib_symbol(a):
    category = a.get("assetCategory") or a.get("assetClass")
    currency = a.get("currency") or a.get("currencyPrimary")
    if not category or not currency:
        raise FeedError("IBKR 缺少 Asset Class 或 Currency")
    if currency != "USD" or category not in ("STK", "OPT"):
        return None
    if category == "STK":
        sym = a.get("symbol", "").strip()
        if not re.fullmatch("[A-Z]{1,10}", sym):
            raise FeedError("IBKR 存在未识别的股票代码")
        return sym
    if number(a.get("multiplier")) != 100:
        raise FeedError("IBKR 存在非标准期权乘数")
    exp = day(a.get("expiry")).strftime("%y%m%d")
    strike = number(a.get("strike")) * 1000
    right = a.get("putCall", "")
    if strike != int(strike) or right not in ("C", "P"):
        raise FeedError("IBKR 期权行权价或方向无效")
    code = symbol_code(f"{a.get('underlyingSymbol', '')}{exp}{right}{int(strike)}")
    if a.get("symbol") and symbol_code(a["symbol"]) != code:
        raise FeedError("IBKR 期权代码与合约信息不一致")
    return code


def parse_flex(root, activity):
    statements = root.findall("./FlexStatements/FlexStatement")
    if len(statements) != 1:
        raise FeedError("每个 IBKR 查询请只选同一个实盘账户")
    stmt = statements[0]
    begin, end = day(stmt.get("fromDate")), day(stmt.get("toDate"))
    account = stmt.get("accountId")
    if not account or begin > end:
        raise FeedError("IBKR 缺少账户或日期范围")
    section = stmt.find("Trades" if activity else "TradeConfirms")
    if section is None and not activity:
        section = stmt.find("TradeConfirmations")
    if section is None:
        raise FeedError("IBKR 报表缺少逐笔成交区段")
    events = []
    for item in section:
        a = item.attrib
        if item.tag not in ("Trade", "TradeConfirm", "TradeConfirmation"):
            raise FeedError("请在 IBKR 只选择 Executions 明细")
        symbol = ib_symbol(a)
        if not symbol:
            continue
        if a.get("levelOfDetail", "EXECUTION").upper() not in ("EXECUTION", "EXECUTIONS"):
            raise FeedError("IBKR 成交明细层级不正确")
        if "CANCEL" in (a.get("transactionType", "") + a.get("buySell", "")).upper():
            raise FeedError("IBKR 有已撤销成交，需要核对")
        traded = day(a.get("tradeDate"))
        if not begin <= traded <= end:
            raise FeedError("IBKR 成交超出查询日期范围")
        ts = re.sub(r"\D", "", a.get("dateTime", ""))
        events.append(fill("ibkr", a.get("ibExecID") or a.get("execID") or a.get("tradeID"),
                           symbol, traded, a.get("buySell", "").lower(),
                           abs(number(a.get("quantity"))), a.get("tradePrice") or a.get("price"),
                           ts[8:14]))
    positions = {}
    if activity:
        block = stmt.find("OpenPositions")
        if block is None:
            raise FeedError("IBKR Activity 缺少 Open Positions")
        for item in block:
            a = item.attrib
            sym = ib_symbol(a)
            if not sym:
                continue
            if (item.tag != "OpenPosition" or a.get("levelOfDetail", "SUMMARY") != "SUMMARY"
                    or sym in positions or day(a.get("reportDate")) != end):
                raise FeedError("IBKR 请选期末 Open Positions / Summary 并包含 Report Date")
            positions[sym] = number(a.get("position") or a.get("quantity"))
    return account, begin, end, unique(events), positions
