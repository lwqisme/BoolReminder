"""Protect the existing views that show live brokerage information."""

import hmac
from functools import wraps

from flask import Response, request

from config.config_manager import ConfigManager
from trade_sync import store
from trade_sync.broker_sync import FeedError, SEED, locked


def require_broker_login():
    auth = request.authorization
    password = ConfigManager().get_web_config().get("update_password")
    if not (password and auth and auth.type == "basic" and auth.username == "bool"
            and hmac.compare_digest(str(password).encode(), (auth.password or "").encode())):
        return Response("需要登录才能查看券商数据", status=401, headers={
            "WWW-Authenticate": 'Basic realm="BoolReminder", charset="UTF-8"',
            "Cache-Control": "no-store",
        })


def install_broker_guard(app):
    original = app.view_functions["api_trade_sync"]

    @wraps(original)
    def legacy_upload():
        if not SEED.exists() and not store.BROKER_LIVE.exists():
            return original()
        try:
            # Don't let a concurrent Google trigger overwrite targets at cutover.
            with locked():
                if store.BROKER_LIVE.exists():
                    return {"success": False, "message": "Google Sheets 同步已关闭"}, 403
                return original()
        except FeedError:
            return {"success": False, "message": "正在核对券商成交，请稍后重试"}, 503

    app.view_functions["api_trade_sync"] = legacy_upload

    @app.before_request
    def require_private_access():
        if not store.BROKER_LIVE.exists():
            return
        if not request.path.startswith(("/drawdown", "/api/drawdown", "/strategy-lab",
                                        "/api/strategy-lab/signals", "/api/strategy-lab/leaps-signals")):
            return
        return require_broker_login()

    @app.after_request
    def prevent_broker_caching(response):
        if store.BROKER_LIVE.exists() and request.authorization:
            response.headers["Cache-Control"] = "private, no-store"
        return response
