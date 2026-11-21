#!/usr/bin/env python3
"""MCP 完整链路测试（unify-gateway）: 统一网关通道 -> listTools(能力集市) / callTool。

前置: DubheHub 网关与控制面已启动、6 工具已注册、DUBHEHUB_AGENT_TOKEN 已配置。
运行: DUBHEHUB_AGENT_TOKEN=xxx python scripts/test_mcp.py
"""
import asyncio
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.mcp import (  # noqa: E402
    TOOL_GET_NEARBY_STORES,
    TOOL_GET_RIGHT_LIST,
    TOOL_GET_WEATHER,
    call_mcp_tool,
    list_mcp_tools,
    mcp_gateway,
)


def test_capability_list():
    """1. 能力集市拉取授权工具清单"""
    tools = list_mcp_tools()
    names = [t["name"] for t in tools]
    print("✅ 能力集市授权工具:", names)
    return tools


def test_gateway_call():
    """2. 经网关通道调用工具（鉴权/scope/凭证由网关承担）"""
    for tool_name, args in [
        (TOOL_GET_WEATHER, {"city": "上海"}),
        (TOOL_GET_RIGHT_LIST, {"userId": 10001002001}),
        (TOOL_GET_NEARBY_STORES, {"location": "五角场"}),
    ]:
        result = call_mcp_tool(tool_name, args)
        assert result, f"{tool_name} 返回为空"
        print(f"✅ {tool_name} 调用成功: {result[:80]}")


async def test_stats():
    """3. 观测: 通道状态与调用统计"""
    await mcp_gateway.start()
    print("✅ 网关门面 stats:", mcp_gateway.stats())


if __name__ == "__main__":
    test_capability_list()
    test_gateway_call()
    asyncio.run(test_stats())
    print("\n全部通过 ✅")
