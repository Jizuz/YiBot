"""DubheHub 网关通道（unify-gateway / spec: gateway-mcp-tools 调用方）。

- call_tool：POST /agent/v1/mcp/yibot-tools，method=工具名 JSON-RPC 组包，
  Bearer agent-token（服务身份）+ 可选 X-On-Behalf-Of（OBO 委托，
  取自 core.request_context 请求级上下文）；
- 解析 result.content / structuredContent 拼文本（与直连 tool_result_text 语义一致）；
- 网关标准化错误映射业务异常（scope 拒绝→话术、401、429、503、JSON-RPC error）；
- list_tools：控制面 GET /internal/capability/list + TTL 缓存 + 显式失效。
"""
import itertools
import json
import logging
import time
from types import SimpleNamespace
from typing import Any

import httpx

from core import request_context
from tools.mcp_gateway.errors import (
    McpAuthError,
    McpCallError,
    McpScopeDeniedError,
    McpToolNotFoundError,
    McpValidationError,
)

logger = logging.getLogger("yibot.mcp.gateway_channel")

MCP_ROUTE = "/agent/v1/mcp/yibot-tools"


class GatewayChannel:
    """DubheHub 网关通道客户端（httpx.AsyncClient 注入可测）。"""

    def __init__(
        self,
        gateway_base: str,
        agent_token: str,
        *,
        control_plane_base: str | None = None,
        agent_id: str = "agent-yibot",
        internal_token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        cache_ttl: float = 300.0,
    ):
        if not gateway_base:
            raise ValueError("gateway_base 必填（DUBHEHUB_GATEWAY_BASE）")
        if not agent_token:
            raise ValueError("agent_token 必填（DUBHEHUB_AGENT_TOKEN）")
        self.gateway_base = gateway_base.rstrip("/")
        self.agent_token = agent_token
        self.control_plane_base = (
            control_plane_base.rstrip("/") if control_plane_base else None)
        self.agent_id = agent_id
        self.internal_token = internal_token
        self._client = http_client
        self._owns_client = http_client is None
        self._cache_ttl = max(1.0, cache_ttl)
        self._tools_cache: list[Any] | None = None
        self._cached_at = 0.0
        self._id_seq = itertools.count(1)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.gateway_base, timeout=30.0)
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # ==================== 工具调用 ====================

    async def call_tool(self, tool_name: str, arguments: dict | None = None) -> str:
        """经网关调用 MCP 工具，返回 content+structuredContent 拼接文本。"""
        body = {
            "jsonrpc": "2.0",
            "id": next(self._id_seq),
            "method": tool_name,
            "params": dict(arguments or {}),
        }
        headers = {"Authorization": f"Bearer {self.agent_token}"}
        obo = request_context.get_bearer_token()
        if obo:
            headers["X-On-Behalf-Of"] = obo
        try:
            resp = await self._http().post(
                MCP_ROUTE, json=body, headers=headers)
        except httpx.HTTPError as e:
            raise McpCallError(
                f"网关不可达（{tool_name}）: {e}") from e
        return self._interpret(tool_name, resp)

    def _interpret(self, tool_name: str, resp: httpx.Response) -> str:
        """统一响应解释：HTTP 状态码 + JSON-RPC error → 业务异常/文本。"""
        try:
            payload = resp.json()
        except ValueError:
            payload = None

        if resp.status_code == 200 and isinstance(payload, dict):
            if "error" in payload:
                self._raise_jsonrpc_error(tool_name, payload["error"])
            return self._result_text(payload.get("result"))

        code = (payload or {}).get("code", "") if isinstance(payload, dict) else ""
        if resp.status_code == 401:
            raise McpAuthError(
                f"网关鉴权失败（agent-token 缺失/无效/过期）: {code}")
        if resp.status_code == 403:
            if code in ("AUTHZ_SCOPE_MISS", "AUTHZ_L2_DENIED"):
                raise McpScopeDeniedError(
                    "当前用户无权访问该数据，已拒绝本次查询")
            if code == "TOOL_NOT_AUTHORIZED":
                raise McpToolNotFoundError(
                    f"工具未授权（网关 RBAC 默认拒绝）: {tool_name}")
            if code == "AUTHZ_UNAVAILABLE":
                raise McpCallError("权限服务暂不可用，请稍后再试")
            raise McpCallError(f"网关拒绝({code})")
        if resp.status_code == 429:
            retry = (payload or {}).get("retry_after") if isinstance(payload, dict) else None
            hint = f"，请 {retry} 秒后重试" if retry else "，请稍后再试"
            raise McpCallError(f"请求过于频繁（{tool_name}）{hint}")
        if resp.status_code == 503:
            raise McpCallError("上游服务暂时不可用（熔断中），请稍后再试")
        raise McpCallError(
            f"网关调用失败（{tool_name}）: HTTP {resp.status_code} {code}")

    @staticmethod
    def _raise_jsonrpc_error(tool_name: str, error: dict) -> None:
        code = error.get("code")
        if code == -32601:
            raise McpToolNotFoundError(
                f"工具未注册: {tool_name}（{error.get('message', '')}）")
        if code == -32602:
            raise McpValidationError(
                f"工具 {tool_name} 参数无效: {error.get('message', '')}")
        raise McpCallError(
            f"工具执行失败（{tool_name}）: {error.get('message', '')}")

    @staticmethod
    def _result_text(result: Any) -> str:
        """content 文本块 + structuredContent 拼接（对齐 client.tool_result_text）。"""
        if result is None:
            return ""
        parts: list[str] = []
        for block in (result.get("content") or []):
            text = block.get("text") if isinstance(block, dict) else None
            if text:
                parts.append(text)
        structured = result.get("structuredContent")
        if structured is not None:
            try:
                parts.append(json.dumps(structured, ensure_ascii=False))
            except (TypeError, ValueError):
                parts.append(str(structured))
        return "\n".join(parts) or json.dumps(result, ensure_ascii=False)

    # ==================== 工具发现 ====================

    async def list_tools(self, force: bool = False) -> list[Any]:
        """控制面能力集市（授权工具）+ TTL 缓存；返回 ToolRegistry 兼容对象列表。"""
        now = time.monotonic()
        if (not force and self._tools_cache is not None
                and now - self._cached_at < self._cache_ttl):
            return self._tools_cache
        if not self.control_plane_base:
            raise McpCallError("控制面地址未配置（DUBHEHUB_CONTROL_PLANE_BASE）")
        headers = {}
        if self.internal_token:
            headers["X-Internal-Token"] = self.internal_token
        url = (f"{self.control_plane_base}/internal/capability/list"
               f"?agentId={self.agent_id}")
        try:
            resp = await self._http().get(url, headers=headers)
        except httpx.HTTPError as e:
            raise McpCallError(f"能力集市不可达: {e}") from e
        if resp.status_code != 200:
            raise McpCallError(
                f"能力集市查询失败: HTTP {resp.status_code}")
        items = (resp.json() or {}).get("tools") or []
        tools = [t for t in (self._to_spec(i) for i in items) if t is not None]
        self._tools_cache = tools
        self._cached_at = time.monotonic()
        return tools

    def invalidate_tools(self) -> None:
        self._tools_cache = None
        self._cached_at = 0.0

    @staticmethod
    def _to_spec(item: dict) -> Any:
        name = item.get("toolName")
        if not name:
            return None
        schema = item.get("inputSchema")
        if isinstance(schema, str):
            try:
                schema = json.loads(schema)
            except ValueError:
                schema = {}
        if not isinstance(schema, dict):
            schema = {}
        return SimpleNamespace(
            name=name,
            description=f"{name}（经统一网关授权的 MCP 工具）",
            inputSchema=schema,
        )
