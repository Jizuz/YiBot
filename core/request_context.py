"""请求级上下文（unify-gateway / spec: gateway-identity）。

OBO 委托令牌透传：网关将用户 Authorization 原样透传至 YiBot，
中间件在请求入口存入 contextvar，mcp_gateway 调 MCP 时取出放入
X-On-Behalf-Of——网关同密钥验签后按用户 scopes 判行级数据权限。
模式与 core/quota 的 meter_uid 一致（contextvar 传播）。
"""

import contextvars

_obo_token_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "obo_token", default=None
)


def set_obo_token(token: str | None):
    """设置当前上下文的委托令牌，返回 Token（用 reset_obo_token 恢复）。"""
    return _obo_token_var.set(token)


def reset_obo_token(token) -> None:
    """复位到 set 之前的状态（请求结束调用，防跨请求泄漏）。"""
    _obo_token_var.reset(token)


def get_obo_token() -> str | None:
    """读取当前上下文委托令牌（完整头值，如 "Bearer xxx"；无则 None）。"""
    return _obo_token_var.get()


def get_bearer_token() -> str | None:
    """提取 Bearer 凭证本体（"Bearer xxx" → "xxx"）；非 Bearer 形态返回 None。"""
    raw = _obo_token_var.get()
    if raw and raw.startswith("Bearer "):
        return raw[len("Bearer "):]
    return None
