"""Install as .preview_server.py only in the isolated detached preview checkout."""
import importlib
import json
from datetime import date, datetime
from pathlib import Path
import re
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from flask import request, jsonify, redirect
import drawdown.position_strategy as ps
from web.app import app, init_app

PAGE = "/strategy-lab/parameter-lab"
GA = "/api/strategy-lab/parameter-lab/leaps-ga-evolve"
HOSTS = {"127.0.0.1:15001", "localhost:15001"}
ORIGINS = {"http://" + h for h in HOSTS} | {"https://boll.aqcloud.ltd"}
READ_PATHS = {PAGE, "/api/strategy-lab/presets", "/api/strategy-lab/parameter-lab/registry"}
opener = build_opener(ProxyHandler({}))
revision = (Path(__file__).parent / ".git" / "HEAD").read_text().strip()
if not re.fullmatch(r"[0-9a-f]{40}", revision):
    raise RuntimeError("Preview requires a detached Git checkout")


def read_only_quotes():
    """Forward a new, fixed price-only message. Never forward user headers or settings."""
    p = request.get_json()
    symbols = list(dict.fromkeys(ps.normalize_longbridge_symbol(s) for s in p["symbols"]))
    req = Request("http://127.0.0.1:5000" + GA, data=json.dumps({
        "symbols": symbols, "start": p["start"], "end": p["end"], "price_only": True
    }).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener.open(req, timeout=90) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 400:
            raise ValueError("没有取得行情，请检查股票代码和日期") from exc
        raise RuntimeError("只读行情服务暂时不可用") from exc
    if not data.get("success"):
        raise RuntimeError("只读行情请求失败")
    return {s: [SimpleNamespace(timestamp=datetime.fromisoformat(d), close=float(v))
                for d, v in items] for s, items in data["price_series_by_symbol"].items()}


def preview_candles(ctx, symbol, start, end):
    return [c for c in ctx.get(symbol, []) if start <= c.timestamp.date() <= end]


app.config.update(LEAPS_PREVIEW=True, MAX_CONTENT_LENGTH=262144)
importlib.import_module("web.app").list_synced_symbols = lambda: []
ps.build_longbridge_quote_context = read_only_quotes
ps.fetch_longbridge_daily_candles = preview_candles


@app.before_request
def preview_only():
    if request.host not in HOSTS:
        return jsonify(success=False, message="Invalid preview host"), 403
    if request.method in {"GET", "HEAD"}:
        if request.path == "/":
            return redirect(PAGE)
        if request.path in READ_PATHS or request.path.startswith("/static/"):
            return None
    elif request.method == "POST" and request.path == GA:
        if request.headers.get("Origin") and request.headers["Origin"] not in ORIGINS:
            return jsonify(success=False, message="Invalid origin"), 403
        if not request.is_json:
            return jsonify(success=False, message="JSON required"), 415
        try:
            p = request.get_json()
            syms = p["symbols"]
            if not isinstance(syms, list) or not 1 <= len(syms) <= 25 or any(
                not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9.\-]{1,24}", s) for s in syms
            ):
                raise ValueError("请选 1 至 25 个有效的股票代码")
            minimum = 0 if p.get("mode") in ("replay", "compare") else 1
            if not minimum <= (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days <= 365 * 30:
                raise ValueError("日期区间须在 30 年以内")
            n, g = int(p.get("population_size") or 30), int(p.get("generations") or 15)
            if not (1 <= n <= 500 and 1 <= g <= 500 and n*g <= 10000):
                raise ValueError("请缩小测试组数或轮数")
        except (TypeError, KeyError, ValueError, OverflowError) as e:
            return jsonify(success=False, message=str(e)), 400
        return None
    return jsonify(success=False, message="仅供模拟，禁止修改配置或信号"), 403


@app.after_request
def preview_page(response):
    response.headers["X-LEAPS-Preview"] = revision[:7]
    return response


if __name__ == "__main__":
    init_app()
    app.run(host="127.0.0.1", port=15001, debug=False, use_reloader=False, threaded=False)
