"""MCP 网关门面（unify-gateway）：工具发现与调用全部经 DubheHub 统一网关通道。

职责链（服务发现/LB/熔断/重试已下沉网关，本层只做）:
  能力集市拉取(控制面 capability/list, TTL 缓存) -> 本地参数校验(fail-fast)
  -> 网关通道调用(鉴权/scope/凭证/限流由网关插件链承担)。
"""
import asyncio
import logging

from pydantic import ValidationError

from tools.mcp_gateway.config import (
    DUBHEHUB_AGENT_TOKEN,
    DUBHEHUB_CONTROL_PLANE_BASE,
    DUBHEHUB_INTERNAL_TOKEN,
    GATEWAY_BASE,
    MCP_TOOL_CACHE_TTL,
)
from tools.mcp_gateway.errors import (  # noqa: F401 - 异常族自此导出（兼容旧导入路径）
    McpAuthError,
    McpCallError,
    McpGatewayError,
    McpNoInstanceError,
    McpScopeDeniedError,
    McpToolNotFoundError,
    McpValidationError,
)
from tools.mcp_gateway.gateway_channel import GatewayChannel
from tools.mcp_gateway.tool_registry import ToolRegistry

logger = logging.getLogger("yibot.mcp.gateway")


class MCPGateway:
    """MCP 网关门面(进程内单例，见模块底部 mcp_gateway)。

    channel 懒构造：未配置 DUBHEHUB_AGENT_TOKEN 时 import 不受影响，
    首次调用给出明确配置错误（测试可注入桩 channel）。
    """

    def __init__(self, channel: GatewayChannel | None = None):
        self._channel = channel
        self.tools = ToolRegistry(ttl=MCP_TOOL_CACHE_TTL)
        self._started = False
        self._stats = {
            "call_total": 0, "call_success": 0, "call_failure": 0,
            "validate_blocked": 0,
        }

    # ==================== 通道 ====================

    @property
    def channel(self) -> GatewayChannel:
        if self._channel is None:
            if not DUBHEHUB_AGENT_TOKEN:
                raise McpCallError(
                    "网关通道未配置：请设置 DUBHEHUB_AGENT_TOKEN"
                    "（控制面 /internal/agent/token 签发）")
            self._channel = GatewayChannel(
                gateway_base=GATEWAY_BASE,
                agent_token=DUBHEHUB_AGENT_TOKEN,
                control_plane_base=DUBHEHUB_CONTROL_PLANE_BASE or None,
                internal_token=DUBHEHUB_INTERNAL_TOKEN or None,
                cache_ttl=MCP_TOOL_CACHE_TTL,
            )
        return self._channel

    # ==================== 生命周期 ====================

    async def start(self) -> None:
        """预热工具缓存；任何失败只记日志不阻塞(降级为首次访问懒加载)。"""
        if self._started:
            return
        self._started = True
        asyncio.create_task(self._safe_warm_tools(), name="mcp-gateway-warm")
        logger.info("MCP 网关门面已启动（统一网关通道: %s）", GATEWAY_BASE)

    async def stop(self) -> None:
        if self._channel is not None:
            await self._channel.aclose()
        self._started = False
        logger.info("MCP 网关门面已停止")

    async def _safe_warm_tools(self) -> None:
        try:
            await self._ensure_tools()
        except Exception as e:  # noqa: BLE001
            logger.warning("工具缓存预热失败(首次访问时重试): %s", e)

    # ==================== 工具发现 ====================

    async def _ensure_tools(self) -> None:
        if not self.tools.empty and not self.tools.stale:
            return
        items = await self.channel.list_tools(force=self.tools.stale)
        self.tools.clear()
        self.tools.update(items, provider="dubhehub-gateway")

    async def list_tools(self) -> list[dict]:
        await self._ensure_tools()
        return [t.as_dict() for t in self.tools.all()]

    async def get_langchain_tools(self) -> list:
        """LangChain 工具列表(异常降级空列表，不阻塞主流程)。"""
        from tools.mcp_gateway.client import McpRemoteTool

        try:
            await self._ensure_tools()
        except Exception as e:  # noqa: BLE001
            logger.error("获取 MCP 工具失败(降级空列表): %s", e)
            return []
        return [
            McpRemoteTool(name=spec.name, description=spec.description, args_schema=spec.args_model)
            for spec in self.tools.all()
        ]

    async def get_langchain_tool_by_name(self, tool_name: str):
        from tools.mcp_gateway.client import McpRemoteTool

        await self._ensure_tools()
        spec = self.tools.get(tool_name)
        if spec is None:
            logger.warning("集市未授权工具 %s(可选工具，调用方将降级处理)", tool_name)
            return None
        return McpRemoteTool(name=spec.name, description=spec.description, args_schema=spec.args_model)

    # ==================== 调用(本地校验 + 网关通道) ====================

    async def call_tool(self, tool_name: str, arguments: dict | None = None) -> str:
        """经统一网关调用 MCP 工具: 存在性校验 -> 参数本地校验 -> 网关通道调用。"""
        self._stats["call_total"] += 1
        # 1) 工具存在性校验(缓存空/失效时先拉取能力集市)
        spec = self.tools.get(tool_name)
        if spec is None:
            await self._ensure_tools()
            spec = self.tools.get(tool_name)
        if spec is None:
            self._stats["validate_blocked"] += 1
            raise McpToolNotFoundError(f"MCP 工具未授权/不存在: {tool_name}")
        # 2) 参数本地校验(fail-fast，不耗网络)
        try:
            args = spec.validate_arguments(arguments)
        except ValidationError as e:
            self._stats["validate_blocked"] += 1
            raise McpValidationError(f"工具 {tool_name} 参数校验失败: {e}") from e
        # 3) 网关通道调用(鉴权/scope/凭证/限流/熔断/重试由网关承担)
        try:
            text = await self.channel.call_tool(tool_name, args)
            self._stats["call_success"] += 1
            return text
        except McpGatewayError:
            self._stats["call_failure"] += 1
            raise

    # ==================== 观测 ====================

    def stats(self) -> dict:
        return {
            "started": self._started,
            "gateway_base": GATEWAY_BASE,
            "channel_ready": self._channel is not None,
            "tools": self.tools.status(),
            "calls": dict(self._stats),
        }


# 进程级单例: 通道/工具缓存全局唯一
mcp_gateway = MCPGateway()
