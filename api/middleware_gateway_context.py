"""网关上下文中间件（unify-gateway）：请求入口捕获透传的 Authorization。

网关 auth/sse 模式将用户 Authorization 原样透传至 YiBot——本中间件
把它存入请求级 contextvar（core.request_context），供 mcp_gateway
构造 OBO 委托头（X-On-Behalf-Of）；请求结束复位，无跨请求泄漏。
"""

import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from core import request_context

logger = logging.getLogger("yibot.api.gateway_context")


class GatewayContextMiddleware(BaseHTTPMiddleware):
    """捕获网关透传的 Authorization 至请求级 contextvar。"""

    async def dispatch(self, request: Request, call_next):
        authorization = request.headers.get("Authorization")
        token = request_context.set_obo_token(authorization)
        try:
            return await call_next(request)
        finally:
            request_context.reset_obo_token(token)
