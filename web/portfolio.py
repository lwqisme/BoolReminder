"""Private, read-only portfolio views."""

import re

from flask import Blueprint, render_template, request

from trade_sync.broker_feeds import FeedError
from trade_sync.broker_web import require_broker_login
from trade_sync.portfolio import load_report
from trade_sync.portfolio_quotes import cache

portfolio = Blueprint("portfolio", __name__, url_prefix="/portfolio")
# Protect both the HTML and the JSON even if the live ledger is missing.
portfolio.before_request(require_broker_login)


@portfolio.after_request
def private_headers(response):
    response.headers.update({
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "object-src 'none'; frame-ancestors 'self'; base-uri 'none'",
    })
    return response


@portfolio.get("", strict_slashes=False)
@portfolio.get("/holding")
@portfolio.get("/sold")
def page():
    return render_template("portfolio.html")


@portfolio.get("/report")
def report():
    book = request.args.get("book", "live")
    view = request.args.get("view", "holding")
    year = request.args.get("year")
    if (book not in ("live", "archive") or view not in ("holding", "sold")
            or (year is not None and not re.fullmatch(r"[0-9]{4}", year))):
        return {"message": "请选择有效的报表和年份。"}, 400
    # A Sold-only view does not need to request market data.
    quote_loader = cache.snapshot if view == "holding" else lambda _: ({}, False)
    try:
        data = load_report(book == "archive", quote_loader, year)
    except FeedError:
        return {"message": "报表与已核对的记录不一致，已暂停显示。请检查迁移数据。"}, 503
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError):
        return {"message": "暂时无法读取完整的成交快照，请稍后再试。"}, 503
    data["counts"] = {key: len(data[key]) for key in ("holding", "sold")}
    data["rows"] = data.pop(view)
    data.pop("sold" if view == "holding" else "holding")
    return data
