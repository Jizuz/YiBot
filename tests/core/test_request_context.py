"""unify-gateway（任务14红）：OBO 委托令牌请求级上下文（spec: gateway-identity）。

- 网关 auth/sse 模式透传 Authorization 至 YiBot；
- GatewayContextMiddleware 在请求入口把 Bearer 令牌存入 contextvar；
- mcp_gateway 调 MCP 时取出放入 X-On-Behalf-Of（行级数据权限委托）；
- 请求结束复位，无跨请求泄漏。
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import request_context


@pytest.fixture(autouse=True)
def _reset():
    yield
    # 防御：用例间不泄漏
    token = request_context.set_obo_token(None)
    request_context.reset_obo_token(token)


# ---------------- contextvar 语义 ----------------

def test_set_get_roundtrip():
    token = request_context.set_obo_token("Bearer abc")
    assert request_context.get_obo_token() == "Bearer abc"
    request_context.reset_obo_token(token)
    assert request_context.get_obo_token() is None


def test_default_is_none():
    assert request_context.get_obo_token() is None


def test_get_raw_bearer_token():
    request_context.set_obo_token("Bearer xyz")
    assert request_context.get_bearer_token() == "xyz"
    request_context.set_obo_token("xyz-no-prefix")
    assert request_context.get_bearer_token() is None, "非 Bearer 形态返回 None"


# ---------------- 中间件：请求入口设置 / 结束复位 ----------------

@pytest.fixture
def client():
    app = FastAPI()

    @app.get("/probe")
    def probe():
        return {"obo": request_context.get_obo_token()}

    from api.middleware_gateway_context import GatewayContextMiddleware

    app.add_middleware(GatewayContextMiddleware)
    with TestClient(app) as c:
        yield c


def test_middleware_sets_context_from_authorization(client):
    resp = client.get("/probe", headers={"Authorization": "Bearer tok-123"})
    assert resp.status_code == 200
    assert resp.json()["obo"] == "Bearer tok-123"


def test_middleware_without_authorization_is_none(client):
    resp = client.get("/probe")
    assert resp.json()["obo"] is None


def test_context_reset_between_requests(client):
    """复位语义（黑盒口径）：带令牌请求后，下一次无 Authorization 请求读不到上次令牌。"""
    client.get("/probe", headers={"Authorization": "Bearer tok-456"})
    resp = client.get("/probe")
    assert resp.json()["obo"] is None, "请求间不得串扰（finally 复位语义）"
