#!/usr/bin/env python3
"""MCP 网关通道离线自测(无需网关/控制面/MySQL): 验证本地校验链与错误映射。

运行: python scripts/test_mcp_gateway_offline.py
（服务发现/LB/熔断/重试已下沉 DubheHub 网关，本脚本只验证 YiBot 侧门面行为）
"""
import asyncio
import logging
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

from tools.mcp_gateway.gateway import mcp_gateway  # noqa: E402
from tools.mcp_gateway.errors import (  # noqa: E402
    McpScopeDeniedError,
    McpToolNotFoundError,
    McpValidationError,
)
from tools.mcp_gateway.gateway_channel import GatewayChannel  # noqa: E402


class StubChannel(GatewayChannel):
    """离线桩：list_tools 固定两工具；call_tool 按脚本模拟网关行为。"""

    def __init__(self):
        super().__init__(gateway_base="http://stub", agent_token="stub-token")
        self.calls = []

    async def list_tools(self, force=False):
        schema = {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        }
        return [
            SimpleNamespace(name="queryWeather", description="查天气",
                            inputSchema=schema),
            SimpleNamespace(name="get_right_list", description="查权益",
                            inputSchema={"type": "object", "properties": {}}),
        ]

    async def call_tool(self, tool_name, arguments=None):
        self.calls.append((tool_name, arguments))
        if tool_name == "get_right_list":
            raise McpScopeDeniedError("当前用户无权访问该数据，已拒绝本次查询")
        return "天气:晴"


async def main():
    mcp_gateway._channel = StubChannel()

    # 1) 工具收敛（能力集市）
    tools = await mcp_gateway.list_tools()
    names = [t["name"] for t in tools]
    assert set(names) == {"queryWeather", "get_right_list"}, names
    print("✅ 能力集市收敛:", names)

    # 2) 本地参数校验 fail-fast（schema 缺 city）
    try:
        await mcp_gateway.call_tool("queryWeather", {})
        raise AssertionError("应触发参数校验失败")
    except McpValidationError as e:
        print("✅ 本地参数校验拦截:", str(e)[:60])

    # 3) 未授权工具本地拦截
    try:
        await mcp_gateway.call_tool("not_registered", {})
        raise AssertionError("应触发工具不存在")
    except McpToolNotFoundError:
        print("✅ 未授权工具拦截")

    # 4) 网关 scope 拒绝透传（业务话术）
    try:
        await mcp_gateway.call_tool("get_right_list", {})
        raise AssertionError("应触发 scope 拒绝")
    except McpScopeDeniedError as e:
        print("✅ 行级数据权限拒绝话术:", e)

    # 5) 正常调用
    text = await mcp_gateway.call_tool("queryWeather", {"city": "北京"})
    assert "晴" in text
    print("✅ 正常调用:", text)

    print("\n离线自测全部通过 ✅")


if __name__ == "__main__":
    asyncio.run(main())
