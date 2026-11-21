"""unify-gateway（任务15红）：DubheHub 网关通道（spec: gateway-mcp-tools 调用方）。

- call_tool：method=工具名 JSON-RPC 组包 + Bearer agent-token（+可选 OBO 委托头）；
- 解析 result.content/structuredContent（与直连 tool_result_text 语义一致）；
- 网关错误映射业务异常（401/403 scope/403 tool/429/503/JSON-RPC error）；
- list_tools：控制面 capability/list + TTL 缓存。
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from core import request_context
from tools.mcp_gateway.errors import (
    McpAuthError,
    McpCallError,
    McpScopeDeniedError,
    McpToolNotFoundError,
    McpValidationError,
)
from tools.mcp_gateway.gateway_channel import GatewayChannel

GW = "http://gw.test:19080"
CP = "http://cp.test:18081"
TOKEN = "agent-token-x"


def make_channel(handler) -> GatewayChannel:
    return GatewayChannel(
        gateway_base=GW,
        agent_token=TOKEN,
        control_plane_base=CP,
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url=GW),
    )


def jsonrpc_result(content_text="ok", structured=None):
    result = {"content": [{"type": "text", "text": content_text}]}
    if structured is not None:
        result["structuredContent"] = structured
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def gw_error(status, code, message="err", **extra):
    body = {"code": code, "code_space": "GATEWAY", "message": message,
            "trace_id": "t-1"}
    body.update(extra)
    return httpx.Response(status, json=body)


def capability_response():
    return {
        "agentId": "agent-yibot",
        "tools": [{
            "mcpId": "mcp-yibot-tools",
            "toolName": "get_right_list",
            "inputSchema": json.dumps({
                "type": "object",
                "properties": {"userId": {"type": "integer"}},
                "required": ["userId"]}),
            "requiredScopes": ["rights:{owner}:read"],
            "ownerParam": "userId",
            "sensitiveFields": [],
            "readWriteTag": 1,
        }],
    }


@pytest.fixture(autouse=True)
def _reset_obo():
    token = request_context.set_obo_token(None)
    yield
    request_context.reset_obo_token(token)


# ---------------- 正向调用 ----------------

def test_call_tool_success_parses_content_and_structured():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["auth"] = request.headers.get("Authorization")
        captured["obo"] = request.headers.get("X-On-Behalf-Of")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=jsonrpc_result(
            "用户权益列表查询成功", structured=[{"userId": 42}]))

    text = asyncio.run(
        make_channel(handler).call_tool("get_right_list", {"userId": 42}))

    assert captured["path"] == "/agent/v1/mcp/yibot-tools"
    assert captured["auth"] == "Bearer " + TOKEN
    assert captured["obo"] is None, "无用户上下文不带 OBO 头"
    assert captured["body"]["jsonrpc"] == "2.0"
    assert captured["body"]["method"] == "get_right_list"
    assert captured["body"]["params"] == {"userId": 42}
    assert "用户权益列表查询成功" in text
    assert "42" in text, "structuredContent 应拼入文本结果"


def test_call_tool_seq_id_monotonic_and_obo_attached():
    ids = []
    obos = []

    def handler(request: httpx.Request) -> httpx.Response:
        ids.append(json.loads(request.content)["id"])
        obos.append(request.headers.get("X-On-Behalf-Of"))
        return httpx.Response(200, json=jsonrpc_result())

    request_context.set_obo_token("Bearer user-token-999")
    channel = make_channel(handler)
    asyncio.run(channel.call_tool("t", {}))
    asyncio.run(channel.call_tool("t", {}))

    assert ids[1] > ids[0], "JSON-RPC id 应递增"
    assert obos[0] == "user-token-999", "OBO 头应携带用户 access"


# ---------------- 网关错误映射 ----------------

def _assert_raises(exc_cls, match=None, handler=None, tool="t"):
    with pytest.raises(exc_cls, match=match):
        asyncio.run(make_channel(handler).call_tool(tool, {}))


def test_scope_miss_maps_to_denied():
    _assert_raises(
        McpScopeDeniedError, match="无权",
        handler=lambda r: gw_error(403, "AUTHZ_SCOPE_MISS"))


def test_tool_not_authorized_maps_to_not_found():
    _assert_raises(
        McpToolNotFoundError,
        handler=lambda r: gw_error(403, "TOOL_NOT_AUTHORIZED"))


def test_l2_unavailable_maps_to_call_error():
    _assert_raises(
        McpCallError, match="稍后再试",
        handler=lambda r: gw_error(403, "AUTHZ_UNAVAILABLE"))


def test_unauthorized_maps_to_auth_error():
    _assert_raises(McpAuthError, handler=lambda r: gw_error(401, "JWT_MISSING"))


def test_rate_limited_maps_with_retry_hint():
    _assert_raises(
        McpCallError, match="频繁|稍后",
        handler=lambda r: httpx.Response(429, json={
            "code": "RATE_LIMITED", "message": "限流", "retry_after": 7}))


def test_circuit_open_maps_to_call_error():
    _assert_raises(McpCallError, handler=lambda r: gw_error(503, "CIRCUIT_OPEN"))


def test_jsonrpc_error_codes_mapped():
    _assert_raises(
        McpToolNotFoundError,
        handler=lambda r: httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32601, "message": "工具未注册"}}))
    _assert_raises(
        McpValidationError,
        handler=lambda r: httpx.Response(200, json={
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32602, "message": "参数无效"}}))


def test_network_error_maps_to_call_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _assert_raises(McpCallError, handler=handler)

# ---------------- 工具发现（capability/list + TTL 缓存） ----------------

def test_list_tools_parses_capability_response():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/internal/capability"):
            captured["agent_id"] = request.url.params.get("agentId")
            return httpx.Response(200, json=capability_response())
        return httpx.Response(500)

    tools = asyncio.run(make_channel(handler).list_tools())
    assert captured["agent_id"] == "agent-yibot"
    assert len(tools) == 1
    assert tools[0].name == "get_right_list"
    assert tools[0].inputSchema["properties"]["userId"]["type"] == "integer"
    assert tools[0].description, "描述缺省时应回退非空占位"


def test_list_tools_ttl_cache_and_invalidate():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=capability_response())

    channel = make_channel(handler)
    asyncio.run(channel.list_tools())
    asyncio.run(channel.list_tools())
    assert calls["n"] == 1, "TTL 内应命中缓存不重复请求"
    channel.invalidate_tools()
    asyncio.run(channel.list_tools())
    assert calls["n"] == 2, "显式失效后应重新拉取"


def test_list_tools_capability_failure_raises():
    channel = make_channel(lambda r: httpx.Response(500))
    with pytest.raises(McpCallError):
        asyncio.run(channel.list_tools())


def test_list_tools_missing_input_schema_tolerated():
    """inputSchema 缺失/畸形：容忍为空 schema（不阻断启动）。"""
    body = {"agentId": "agent-yibot", "tools": [{
        "mcpId": "m", "toolName": "bare_tool",
        "requiredScopes": [], "ownerParam": "",
        "sensitiveFields": [], "readWriteTag": 1}]}

    tools = asyncio.run(
        make_channel(lambda r: httpx.Response(200, json=body)).list_tools())
    assert tools[0].name == "bare_tool"
    assert tools[0].inputSchema == {}
