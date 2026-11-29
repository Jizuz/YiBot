"""multi-intent-orchestration（任务4红）：tool_agent 只读工具执行域。

契约（design §接口契约 / tasks 任务4）：
- 消费 current_intent（队首意图原文）→ 绑定白名单工具的模型单次调用
  → parallel tool_calls 并发执行 → 汇总一条 AIMessage 回 supervisor；
- 零记忆槽写入（不触碰 symptom/education/triage/rights_memory）；
- 单工具失败容错（失败项话术说明，不阻断其余结果）；
- current_intent 用后清空；缺省容错。
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import orchestration.supervisor as sup
from orchestration.sub_agent import tool_agent


class FakeTool:
    def __init__(self, name, result=None, error=None):
        self.name = name
        self.result = result
        self.error = error
        self.calls = []

    async def arun(self, args, *a, **k):
        self.calls.append(args)
        if self.error:
            raise RuntimeError(self.error)
        return self.result

    async def ainvoke(self, args, *a, **k):
        return await self.arun(args)


class FakeBoundModel:
    """返回带 tool_calls 的 AIMessage（模拟 parallel tool calls）。"""

    def __init__(self, tool_calls):
        self.tool_calls = tool_calls
        self.invoked = []

    async def ainvoke(self, msgs, *a, **k):
        self.invoked.append(msgs)
        return AIMessage(content="", tool_calls=self.tool_calls)


def _state(current_intent=None, **extra):
    base = {
        "messages": [HumanMessage(content="查下上海天气和附近门店")],
        "user_id": 1,
        "session_id": "s1",
        "current_intent": current_intent,
    }
    base.update(extra)
    return base


TWO_CALLS = [
    {"name": "queryWeather", "args": {"city": "上海"}, "id": "c1"},
    {"name": "get_nearby_stores", "args": {"location": "五角场"}, "id": "c2"},
]


@pytest.fixture(autouse=True)
def _model(monkeypatch):
    bound = FakeBoundModel(TWO_CALLS)

    class _Root:
        def bind_tools(self, tools):
            self.bound = tools
            return bound

    from orchestration.model_provider import reset_models, set_model

    set_model(_Root())
    yield bound
    reset_models()


@pytest.fixture(autouse=True)
def _tools(monkeypatch):
    weather = FakeTool("queryWeather", result="上海：晴 18℃")
    stores = FakeTool("get_nearby_stores", result="拜尔齿科五角场店 距离10km")
    table = {"queryWeather": weather, "get_nearby_stores": stores}

    async def _fake_get(name):
        return table[name]

    monkeypatch.setattr(
        "orchestration.sub_agent.tool_agent._get_tool_by_name", _fake_get)
    return table


def test_executes_tools_and_returns_to_supervisor():
    state = _state(current_intent={"kind": "weather",
                                   "text": "上海天气和附近门店", "priority": 6})
    cmd = asyncio.run(tool_agent.tool_agent_node(state))

    assert cmd.goto == "supervisor", "执行完回 supervisor 继续消化"
    assert cmd.update["current_intent"] is None, "意图用后清空"
    msg = cmd.update["messages"][0]
    assert "晴" in msg.content and "五角场" in msg.content, "汇总两条工具结果"


def test_zero_memory_slots_written():
    state = _state(current_intent={"kind": "weather", "text": "x", "priority": 6})
    cmd = asyncio.run(tool_agent.tool_agent_node(state))
    for key in ("symptom_memory", "education_memory", "triage_memory",
                "rights_memory"):
        assert key not in (cmd.update or {}), f"零记忆槽约束被破坏: {key}"


def test_single_tool_failure_tolerated():
    failing = FakeTool("queryWeather", error="网关超时")
    import orchestration.sub_agent.tool_agent as ta

    original = ta._get_tool_by_name

    async def _partial(name):
        if name == "queryWeather":
            return failing
        return await original(name)

    ta._get_tool_by_name = _partial
    try:
        state = _state(current_intent={"kind": "weather", "text": "x", "priority": 6})
        cmd = asyncio.run(tool_agent.tool_agent_node(state))
    finally:
        ta._get_tool_by_name = original

    msg = cmd.update["messages"][0]
    assert "五角场" in msg.content, "失败项不阻断其余工具结果"
    assert "暂时" in msg.content or "失败" in msg.content, "失败项有话术说明"


def test_intent_text_passed_to_model(_model):
    state = _state(current_intent={"kind": "weather", "text": "上海天气如何",
                                   "priority": 6})
    asyncio.run(tool_agent.tool_agent_node(state))
    assert any("上海天气如何" in str(m.content) for m in _model.invoked[0])


def test_missing_current_intent_falls_back_to_last_user_text(_model):
    state = _state(current_intent=None)
    cmd = asyncio.run(tool_agent.tool_agent_node(state))
    assert cmd.goto == "supervisor"
    assert "晴" in cmd.update["messages"][0].content, "缺省取尾部用户消息兜底"


def test_supervisor_passes_head_intent_as_current(monkeypatch):
    """supervisor 出队时写 current_intent（队首意图传递给执行域）。"""
    spy_result = {
        "intents": [{"kind": "weather", "text": "看天气", "priority": 6}],
        "emergency": False, "degraded": False}

    async def spy(text, model=None):
        return spy_result

    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = {
        "messages": [HumanMessage(content="看天气")],
        "user_id": 1, "session_id": "s1", "agent_turn_count": 0}

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "tool_agent"
    assert cmd.update["current_intent"] == {"kind": "weather", "text": "看天气",
                                            "priority": 6}, "队首意图传递"


def test_graph_registers_tool_agent_node():
    g = sup.build_graph(checkpointer=None)
    node_names = set(getattr(g, "nodes", {}).keys()) if hasattr(g, "nodes") else set()
    assert "tool_agent" in node_names, "图须注册 tool_agent 节点"
