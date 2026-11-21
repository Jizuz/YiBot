"""MCP 工具层兼容门面（unify-gateway：实现迁至 tools/mcp_gateway 包）。

保留公开接口供既有调用方(education/rights/chit_chat Agent、脚本)零改动使用:
- get_mcp_tools / get_mcp_tool_by_name: 经网关(能力集市 + 本地校验)
- SseMcpClient / McpRemoteTool / build_sse_url / tool_result_text: 自 client 平移
  (SseMcpClient 为标准 MCP 直连调试工具，生产路径必须显式传 url)
- list_mcp_tools / call_mcp_tool: 一次性便捷接口(脚本/调试用)
"""
import asyncio

from langchain_core.tools import BaseTool

from tools.mcp_gateway.config import (
    MCP_TIMEOUT,
    SEARCH_KB_TOOL_DESC,
    TOOL_GET_NEARBY_STORES,
    TOOL_GET_RIGHT_LIST,
    TOOL_GET_WEATHER,
    TOOL_SEARCH_KNOWLEDGE_BASE,
)
from tools.mcp_gateway.client import McpRemoteTool
from tools.mcp_gateway.client import SseMcpClient, build_sse_url, tool_result_text
from tools.mcp_gateway.errors import (  # noqa: F401 - 异常族转出
    McpAuthError,
    McpCallError,
    McpGatewayError,
    McpNoInstanceError,
    McpScopeDeniedError,
    McpToolNotFoundError,
    McpValidationError,
)
from tools.mcp_gateway.gateway import mcp_gateway

__all__ = [
    "MCP_TIMEOUT", "TOOL_GET_WEATHER", "TOOL_GET_RIGHT_LIST", "TOOL_GET_NEARBY_STORES",
    "TOOL_SEARCH_KNOWLEDGE_BASE", "SEARCH_KB_TOOL_DESC",
    "SseMcpClient", "McpRemoteTool", "build_sse_url", "tool_result_text",
    "list_mcp_tools", "call_mcp_tool",
    "get_mcp_tools", "get_mcp_tool_by_name", "mcp_gateway",
]


# ==================== 便捷同步接口(走网关: 本地校验 -> 网关通道) ====================
# 注意: 不可在已运行的事件循环内调用(如 FastAPI 异步路由)，异步场景请直接 await mcp_gateway.*

async def _list_tools_once() -> list[dict]:
    return await mcp_gateway.list_tools()


async def _call_tool_once(tool_name: str, arguments: dict | None = None) -> str:
    return await mcp_gateway.call_tool(tool_name, arguments)


def list_mcp_tools() -> list[dict]:
    """同步 listTools: 返回能力集市授权工具清单(name/description/inputSchema)。"""
    return asyncio.run(_list_tools_once())


def call_mcp_tool(tool_name: str, arguments: dict | None = None) -> str:
    """同步 callTool: 经网关(本地校验 -> 网关通道)并返回文本结果。"""
    return asyncio.run(_call_tool_once(tool_name, arguments))


# ==================== Agent 主入口(零改动兼容) ====================

async def get_mcp_tools() -> list[BaseTool]:
    """供 LangChain Agent 使用的主入口: 经网关收敛工具列表；失败降级空列表。"""
    return await mcp_gateway.get_langchain_tools()


async def get_mcp_tool_by_name(tool_name: str) -> BaseTool | None:
    """按名称获取单个 MCP 工具(可选工具模式)；未授权/网关异常返回 None 由调用方降级。"""
    try:
        return await mcp_gateway.get_langchain_tool_by_name(tool_name)
    except Exception:  # noqa: BLE001
        return None
