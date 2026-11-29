"""tool_agent：只读工具执行域（multi-intent-orchestration 任务4）。

消费队首只读意图（weather 等）→ 绑定白名单工具的模型单次调用
→ parallel tool_calls 并发执行（经 MCP 网关通道）→ 汇总一条 AIMessage
回 supervisor 继续消化。零记忆槽写入（不触碰任何子 Agent 私有记忆）。
"""

import asyncio
import logging

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.types import Command

from orchestration.model_provider import get_model

logger = logging.getLogger("orchestration.tool_agent")

# 只读工具白名单（经控制面能力集市授权的 MCP 工具）
READONLY_TOOL_WHITELIST = ("queryWeather", "get_nearby_stores")

TOOL_AGENT_PROMPT = (
    "你是只读查询执行器：根据用户意图选择合适的工具调用"
    "（仅限提供的工具，不要编造工具名），一次可以并行调用多个工具。"
)


async def _get_tool_by_name(name: str):
    """从 MCP 网关通道取 LangChain 工具（集市授权；未授权返回 None）。"""
    from tools.mcp_gateway.gateway import mcp_gateway

    return await mcp_gateway.get_langchain_tool_by_name(name)


async def _exec_tool_call(tc: dict) -> str:
    tool = await _get_tool_by_name(tc.get("name", ""))
    if tool is None:
        raise RuntimeError(f"工具未授权/不存在: {tc.get('name')}")
    return await tool.ainvoke(tc.get("args") or {})


async def tool_agent_node(state) -> Command:
    """只读意图执行：并行工具调用 → 汇总 → 回 supervisor（零记忆槽）。"""
    intent = state.get("current_intent") or {}
    text = intent.get("text")
    if not text:
        # 兜底：缺省意图时取尾部用户消息原文
        msgs = state.get("messages") or []
        last = msgs[-1] if msgs else None
        text = (last.content if isinstance(last.content, str)
                else str(last.content)) if last else "查询"

    tools = []
    for name in READONLY_TOOL_WHITELIST:
        tool = await _get_tool_by_name(name)
        if tool is not None:
            tools.append(tool)
    if not tools:
        return Command(goto="supervisor", update={
            "messages": [AIMessage(content="查询工具暂不可用，请稍后再试")],
            "current_intent": None})

    bound = get_model().bind_tools(tools)
    resp = await bound.ainvoke([
        SystemMessage(content=TOOL_AGENT_PROMPT),
        HumanMessage(content=text)])

    tool_calls = getattr(resp, "tool_calls", None)
    if not tool_calls:
        # 模型直接回答（无工具调用）
        return Command(goto="supervisor", update={
            "messages": [resp], "current_intent": None})

    # 并行执行（单失败容错：gather return_exceptions，失败项话术说明）
    results = await asyncio.gather(
        *(_exec_tool_call(tc) for tc in tool_calls), return_exceptions=True)
    parts: list[str] = []
    for tc, r in zip(tool_calls, results):
        name = tc.get("name", "unknown")
        if isinstance(r, Exception):
            logger.warning("tool %s failed: %s", name, r,
                           extra={"event": "tool_agent_fail", "tool": name})
            parts.append(f"【{name}】查询暂时不可用，请稍后再试")
        else:
            parts.append(f"【{name}】{r}")
    summary = AIMessage(content="\n".join(parts))
    return Command(goto="supervisor", update={
        "messages": [summary], "current_intent": None})
