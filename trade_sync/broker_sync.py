"""Server-side broker reconciliation. Run with python -m trade_sync.broker_sync."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import fcntl
from getpass import getpass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from trade_sync import store
from trade_sync.broker_feeds import (
    FeedError, NY, addresses, day, fetch_flex, flex_get, number, parse_flex,
    read_longbridge, symbol_code, unique,
)

DIR = store.TRADE_SYNC_DIR / "brokers"
SEED = DIR / "baseline.json"
CHECK = DIR / "check.json"
STATE = DIR / "status.json"
CREDENTIALS = store.ROOT_DIR / "config" / ".broker-flex.json"
ACTIVITY = DIR / "activity.json"
LOG = logging.getLogger(__name__)


def put(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def get(path):
    return json.loads(path.read_text("utf-8"))


@contextmanager
def locked():
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DIR / ".sync.lock").open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FeedError("已有同步任务，请稍后重试") from None
        yield


def read_baseline():
    meta = get(store.LATEST_DIR / "trades_latest.json")
    rows = []
    for sym in meta["symbols"]:
        snap = get(store.BY_SYMBOL_DIR / (sym + ".json"))
        if snap["sync_version"] != meta["sync_version"]:
            raise FeedError("表格正在更新，请重试")
        for row in snap["rows"]:
            if (symbol_code(row["symbol"]) != row["symbol"]
                    or not row["longbridge_symbol"].endswith(".US")
                    or row["side"] not in ("buy", "sell") or number(row["shares"]) <= 0):
                raise FeedError("旧表存在暂不支持的交易")
            # Keep trade annotations, leave unrelated spreadsheet columns in place.
            event = {k: v for k, v in row.items() if k != "raw"}
            if event["symbol"].endswith(".US"):
                # The old spreadsheet stores option shares, not contracts.
                qty = number(row["shares"])
                amount = number(row["amount"])
                if qty % 100 or abs(amount - qty * number(row["price"])) > Decimal("0.01"):
                    raise FeedError("无法确认旧表期权数量单位，请核对")
                event["shares"] = int(qty / 100)
            rows.append(event)
    if not rows or len(rows) != meta["normalized_rows"]:
        raise FeedError("旧表记录不完整")
    return {"cutoff": max(r["trade_date"] for r in rows), "rows": rows}


def positions(rows):
    net = defaultdict(Decimal)
    for r in rows:
        net[r["symbol"]] += number(r["shares"]) * (1 if r["side"] == "buy" else -1)
    return net


def reconcile(rows, lb, ib, opening=None):
    actual = positions(rows)
    for sym, qty in (opening or {}).items():
        # A verified position with no execution is inventory for reconciliation
        # only. Never create a fictitious purchase, price or strategy input.
        actual[sym] += number(qty)
    errors = {}
    for key in sorted(set(actual) | set(lb) | set(ib)):
        left, right = number(lb.get(key, 0)), number(ib.get(key, 0))
        if left < 0 or right < 0 or abs(actual[key] - left - right) > Decimal("0.000001"):
            errors[key] = dict(replay=str(actual[key]), longbridge=str(left), ibkr=str(right))
    return errors


def migration_inputs(seed, account_hash):
    reviewed = seed.get("verified_history")
    if not reviewed:
        return seed["rows"], {}
    if reviewed["account_hash"] != account_hash or reviewed["asof"] != seed["cutoff"]:
        raise FeedError("迁移记录与账户或截止日不一致")
    extra = unique(reviewed["executions"])
    for r in extra:
        if r["broker"] != "ibkr" or day(r["trade_date"]) > day(seed["cutoff"]):
            raise FeedError("补录成交来源或日期不符合迁移范围")
        if any(all(r[k] == old[k] for k in ("symbol", "trade_date", "side", "shares", "price"))
               for old in seed["rows"]):
            raise FeedError("旧表中已存在相同成交，请重新核对")
    rows = seed["rows"] + extra
    opening = reviewed["opening_positions"]
    for sym, qty in opening.items():
        if (number(qty) <= 0 or number(qty) != number(reviewed["statement_positions"].get(sym))
                or any(r["symbol"] == sym for r in rows)):
            raise FeedError("期初持仓与券商期末报表或旧表不符")
    return rows, opening


def read_ibkr(credentials, first, now, previous, refresh=False):
    servers = addresses(doh=True)
    token = credentials["token"]
    today = now.astimezone(NY).date()
    # Keep the account identifier and Flex credentials out of the public app and logs.
    cached = get(ACTIVITY) if ACTIVITY.exists() and not refresh else None
    if (not cached or now - datetime.fromisoformat(cached["fetched"]) > timedelta(hours=4)
            or cached["day"] != str(today)):
        report = fetch_flex(servers, token, credentials["activity"], 365)
        acct, start, end, rows, pos = parse_flex(report, True)
        cached = dict(fetched=now.isoformat(), day=str(today), account=acct, start=str(start),
                      end=str(end), rows=[r for r in rows if day(r["trade_date"]) >= first],
                      positions={k: str(v) for k, v in pos.items()})
    start, end = day(cached["start"]), day(cached["end"])
    if end < today - timedelta(days=6) or end >= today or end < first - timedelta(days=1):
        raise FeedError("IBKR Activity 报表期末日期不合适，请核对最近已结算的报告日")
    last_end = day(previous["ib_end"]) if previous else first - timedelta(days=1)
    if start > last_end + timedelta(days=1) or end < last_end:
        raise FeedError("IBKR Activity 报表没有连续覆盖旧表之后的日期")
    acct_hash = hashlib.sha256(cached["account"].encode()).hexdigest()
    if previous and previous["account_hash"] != acct_hash:
        raise FeedError("IBKR 账户与上次成功同步的账户不一致")
    confirm = fetch_flex(servers, token, credentials["confirm"], 7)
    acct, cstart, cend, current, _ = parse_flex(confirm, False)
    if acct != cached["account"]:
        raise FeedError("两份 IBKR 查询的账户不一致")
    if cstart > end + timedelta(days=1) or cend < today - timedelta(days=max(0, today.weekday() - 4)):
        raise FeedError("IBKR 成交确认未覆盖到最近交易日，请检查查询日期")
    put(ACTIVITY, cached)
    settled = [r for r in previous.get("ib_rows", []) if day(r["trade_date"]) < start]
    settled += cached["rows"]
    # Activity takes precedence for completed days. Confirmations can carry a
    # different execution ID for a trade that is also in the Activity report.
    fresh = [r for r in current if day(r["trade_date"]) > end and day(r["trade_date"]) >= first]
    expected = positions(fresh)
    for k, v in cached["positions"].items():
        expected[k] += number(v)
    return unique(settled + fresh), expected, str(end), acct_hash


def option_lots(rows):
    # The deployed LEAPS reader de-duplicates identical rows without checking
    # execution IDs. Combine equal-priced fills for that reader only. Retain
    # individual broker fills in the ledger for subsequent verification.
    lots = {}
    for row in rows:
        key = row["trade_date"], row["side"], row["price"]
        if key not in lots:
            lots[key] = dict(row)
        else:
            lot = lots[key]
            lot["shares"] += row["shares"]
            lot["amount"] += row["amount"]
            for k in ("raw", "execution_id", "broker", "source_row_index"):
                lot.pop(k, None)
    return list(lots.values())


def build_live(baseline, lb_rows, ib_rows, ib_end, acct_hash, now):
    grouped = defaultdict(list)
    for r in baseline["rows"] + lb_rows + ib_rows:
        grouped[r["symbol"]].append(r)
    by_symbol = {}
    for symbol, rows in grouped.items():
        rows.sort(key=lambda r: (r["trade_date"], r.get("execution_time", "")))
        if symbol.endswith(".US"):
            rows = option_lots(rows)
        version = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:24]
        by_symbol[symbol] = dict(symbol=symbol, longbridge_symbol=rows[0]["longbridge_symbol"],
                                 trade_count=len(rows), rows=rows, updated_at=now.isoformat(),
                                 sync_version="brokers_" + version)
    return dict(by_symbol=by_symbol, synced_at=now.isoformat(), ib_end=ib_end,
                account_hash=acct_hash, ib_rows=ib_rows, lb_rows=lb_rows)


def synchronize(now, new_credentials=None):
    import yaml
    seed = get(SEED)
    first = day(seed["cutoff"]) + timedelta(days=1)
    previous = get(store.BROKER_LIVE) if store.BROKER_LIVE.exists() else {}
    start = first
    if previous:
        start = max(first, datetime.fromisoformat(previous["synced_at"]).astimezone(NY).date()
                    - timedelta(days=14))
    config = yaml.safe_load((store.ROOT_DIR / "config" / "config.yaml").read_text("utf-8"))
    recent, lb_pos = read_longbridge(config["longbridge"]["oauth_client_id"], start, now)
    lb = unique([r for r in previous.get("lb_rows", []) if day(r["trade_date"]) < start] + recent)
    summary = dict(time=now.isoformat(), cutoff=seed["cutoff"], legacy=len(seed["rows"]),
                   longbridge=len(lb), longbridge_positions=len(lb_pos))
    if not new_credentials and not CREDENTIALS.exists():
        if previous:
            raise FeedError("缺少 IBKR 配置，停止更新")
        put(CHECK, dict(longbridge=lb, positions={k: str(v) for k, v in lb_pos.items()}))
        return dict(summary, status="waiting_for_ibkr")
    creds = new_credentials or get(CREDENTIALS)
    ib, ib_pos, end, account = read_ibkr(creds, first, now, previous, bool(new_credentials))
    if new_credentials:
        put(CREDENTIALS, new_credentials)
    base_rows, opening = migration_inputs(seed, account)
    diff = reconcile(base_rows + lb + ib, lb_pos, ib_pos, opening)
    put(CHECK, dict(differences=diff, checked_at=now.isoformat(), activity_end=end))
    summary.update(ibkr=len(ib), activity_end=end, differences=len(diff),
                   restored=len(base_rows) - len(seed["rows"]), opening_positions=len(opening))
    if diff:
        return dict(summary, status="mismatch")
    if not previous and read_baseline() != {k: seed[k] for k in ("cutoff", "rows")}:
        raise FeedError("预览期间旧表成交有变，请重新执行 init 核对截止日期")
    live = build_live({"rows": base_rows}, lb, ib, end, account, now)
    live["opening_positions"] = opening
    live["positions"] = {k: str(number(lb_pos.get(k, 0)) + number(ib_pos.get(k, 0)))
                         for k in set(lb_pos) | set(ib_pos)}
    put(store.BROKER_LIVE, live)
    return dict(summary, status="live")


def run_sync(credentials=None):
    now = datetime.now(timezone.utc)
    try:
        result = synchronize(now, credentials)
    except Exception as exc:
        # Network exceptions can include the full Flex URL with its token.
        result = dict(time=now.isoformat(), status="error",
                      reason=str(exc) if isinstance(exc, FeedError) else type(exc).__name__)
    put(STATE, result)
    return result


def scheduled_sync():
    if not SEED.exists():
        return
    try:
        with locked():
            if SEED.exists():
                result = run_sync()
                LOG.info("券商成交核对 %s", result)
    except Exception as exc:
        LOG.warning("券商同步未完成 %s", type(exc).__name__)


def require_fresh_snapshot():
    if not store.BROKER_LIVE.exists():
        return
    state = get(STATE)
    age = datetime.now(timezone.utc) - datetime.fromisoformat(get(store.BROKER_LIVE)["synced_at"])
    if state["status"] != "live" or not timedelta(0) <= age <= timedelta(minutes=20):
        raise FeedError("券商同步未通过或已过期，暂停发送策略信号，请检查 broker_sync status")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "sync", "status", "configure", "probe", "rollback"])
    action = parser.parse_args().command
    if action == "probe":
        root = flex_get(addresses(True), "SendRequest", {"v": 3})
        if root.tag != "FlexStatementResponse":
            raise FeedError("IBKR HTTPS 接口响应异常")
        print("IBKR Flex HTTPS 正常（未使用凭证）")
        return 0
    if action == "status":
        print(json.dumps(get(STATE) if STATE.exists() else {"status": "off"}, ensure_ascii=False))
        print("当前来源", "IBKR + 长桥" if store.BROKER_LIVE.exists() else "Google Sheets")
        return 0
    credentials = None
    if action == "configure":
        if not sys.stdin.isatty():
            raise FeedError("请在交互终端中录入凭证")
        print("旧表记录保留到", get(SEED)["cutoff"], "（含当日）。对账通过后自动切换。")
        activity = input("Activity Query ID: ").strip()
        confirm = input("Trade Confirmation Query ID: ").strip()
        token = getpass("Flex Token（隐藏输入）: ").strip()
        if (not activity.isdigit() or not confirm.isdigit() or activity == confirm
                or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", token)):
            raise FeedError("查询 ID 或令牌格式不正确")
        credentials = dict(activity=activity, confirm=confirm, token=token)
    with locked():
        if action == "rollback":
            if input("恢复旧表数据和上报接口？输入 ROLLBACK 确认：") != "ROLLBACK":
                return 1
            if store.BROKER_LIVE.exists():
                store.BROKER_LIVE.replace(DIR / ("backup-" + str(datetime.now().timestamp()) + ".json"))
            SEED.unlink(missing_ok=True)
            CREDENTIALS.unlink(missing_ok=True)
            ACTIVITY.unlink(missing_ok=True)
            put(STATE, {"status": "off"})
            return 0
        if action == "init":
            if store.BROKER_LIVE.exists():
                raise FeedError("已启用券商数据，不能覆盖历史起点")
            put(SEED, read_baseline())
        if not SEED.exists():
            raise FeedError("请先初始化旧表快照")
        result = run_sync(credentials)
        print(json.dumps(result, ensure_ascii=False))
        if result["status"] == "live":
            print("持仓核对通过，已开始使用两家券商的成交。可停用 Google 表格的自动触发器。")
        if result["status"] == "mismatch":
            print("持仓差异已保存在服务器 check.json，保留原数据，等待核对。")
        return int(result["status"] not in ("live", "waiting_for_ibkr"))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FeedError as error:
        sys.exit(str(error))
    except Exception as error:
        sys.exit("操作失败：" + type(error).__name__)
