"""API 入口访问日志中间件（unify-gateway 联调观测）。

每个 HTTP 请求进入 API 层时打印一行结构化 INFO 日志：
method + path(+query) + 来源 + 网关身份提示（X-User-Id），
trace_id 由 core/logging 的 LogRecord 工厂自动注入（须挂在 TraceIdMiddleware 内层）。
不打请求体（大小与敏感面控制；敏感字段脱敏由日志工厂兜底）。
"""

import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger("yibot.api.access")


class ApiAccessLogMiddleware(BaseHTTPMiddleware):
    """API 入口一行日志（event=api_access）。"""

    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else "-"
        uid_hint = request.headers.get("X-User-Id") or "-"
        query = f"?{request.url.query}" if request.url.query else ""
        logger.info(
            "%s %s%s from=%s uid=%s",
            request.method, request.url.path, query, client, uid_hint,
            extra={
                "event": "api_access",
                "method": request.method,
                "path": request.url.path,
                "client": client,
                "uid": uid_hint,
            },
        )
        return await call_next(request)
