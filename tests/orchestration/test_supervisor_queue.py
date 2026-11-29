"""multi-intent-orchestration（任务3红）：supervisor_node 队列化改造。

契约（design §架构设计 / tasks 任务3）：
- 新输入（尾部 HumanMessage）→ 拆解 + 仲裁 + 出队路由 + intent_queue 写回；
- 无新输入（尾部 AIMessage）→ 仅消化存量（**拆解调用次数 0**）；
- 队列空 → final_response 收尾（FINISH 判断权收归代码）；
- MULTI_INTENT_ENABLED=false → 原 SupervisorDecision.route 单选分支（回退）；
- 硬路由三段原样保留；旧 state 无 intent_queue 字段兼容。
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

import orchestration.supervisor as sup
from config.settings import get_settings
from orchestration.struct.schemas import SupervisorDecision


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("MULTI_INTENT_ENABLED", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _state(messages, **extra):
    base = {
        "messages": messages,
        "user_id": 1,
        "session_id": "s1",
        "agent_turn_count": 0,
    }
    base.update(extra)
    return base


def make_decompose_spy(result):
    """拆解桩：记录调用次数，返回固定拆解结果。"""
    calls = {"n": 0}

    async def spy(text, model=None):
        calls["n"] += 1
        return result

    return spy, calls


DECOMPOSED = {
    "intents": [
        {"kind": "symptom", "text": "头疼", "priority": 2},
        {"kind": "weather", "text": "天气", "priority": 6},
    ],
    "emergency": False, "degraded": False,
}


# ---------------- 新输入：拆解 + 出队路由 ----------------

def test_new_input_decomposes_and_routes_queue_head(monkeypatch):
    spy, calls = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="我头疼，顺便看天气")])

    cmd = asyncio.run(sup.supervisor_node(state))

    assert calls["n"] == 1, "新输入拆解恰好 1 次"
    assert cmd.goto == "symptom_agent", "队首 symptom 路由"
    assert cmd.update["intent_queue"] == [
        {"kind": "weather", "text": "天气", "priority": 6}], "剩余队列写回"
    assert cmd.update["intent_total"] == 2
    assert cmd.update["active_agent"] == "symptom_agent"


# ---------------- 无新输入：仅消化（Token 零浪费）----------------

def test_no_new_input_consumes_without_decompose(monkeypatch):
    spy, calls = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state(
        [HumanMessage(content="问题"), AIMessage(content="已答")],
        intent_queue=[{"kind": "weather", "text": "天气", "priority": 6}],
        intent_total=2)

    cmd = asyncio.run(sup.supervisor_node(state))

    assert calls["n"] == 0, "无新输入不得调拆解（Token 零浪费）"
    assert cmd.goto == "tool_agent", "存量队首 weather → tool_agent"
    assert cmd.update["intent_queue"] == [], "出队"


def test_empty_queue_no_new_input_finishes(monkeypatch):
    spy, calls = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="q"), AIMessage(content="a")])

    cmd = asyncio.run(sup.supervisor_node(state))

    assert calls["n"] == 0
    assert cmd.goto == "final_response", "队列空即收尾"
    assert cmd.update.get("next_agent") is None


# ---------------- 急症：清队转分诊 ----------------

def test_emergency_routes_triage_and_clears(monkeypatch):
    spy, calls = make_decompose_spy({
        "intents": [{"kind": "triage", "text": "胸痛", "priority": 1}],
        "emergency": True, "degraded": False})
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state(
        [HumanMessage(content="突然胸痛")],
        intent_queue=[{"kind": "weather", "text": "旧", "priority": 6}])

    cmd = asyncio.run(sup.supervisor_node(state))

    assert cmd.goto == "triage_agent", "急症路由分诊"
    assert cmd.update["intent_queue"] == [], "原队列整体丢弃（清队）"


# ---------------- 回退开关：原单选分支 ----------------

class _RouteModel:
    def __init__(self, route):
        self.route = route

    def with_structured_output(self, schema):
        route_model = self

        class _Runner:
            async def ainvoke(self, msgs, *a, **k):
                return SupervisorDecision(route=route_model.route, reason="r")

        return _Runner()


def test_disabled_switch_uses_original_route(monkeypatch):
    monkeypatch.setenv("MULTI_INTENT_ENABLED", "false")
    get_settings.cache_clear()
    spy, calls = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    monkeypatch.setattr(sup, "model", _RouteModel("rights_agent"))

    state = _state([HumanMessage(content="查权益")])
    cmd = asyncio.run(sup.supervisor_node(state))

    assert calls["n"] == 0, "开关关闭不走拆解"
    assert cmd.goto == "rights_agent", "原 SupervisorDecision.route 单选"
    assert "intent_queue" not in (cmd.update or {}), "回退分支不写队列"


# ---------------- 硬路由三段原样回归 ----------------

def test_hard_route_pending_symptom_collect_unchanged(monkeypatch):
    spy, calls = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="x")], pending_symptom_collect=True)

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "symptom_agent"
    assert cmd.update["pending_symptom_collect"] is False, "标记消费语义不变"
    assert calls["n"] == 0


def test_hard_route_pending_triage_unchanged(monkeypatch):
    spy, _ = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="x")], pending_triage=True)

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "triage_agent"


def test_hard_route_appointing_unchanged(monkeypatch):
    spy, _ = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state(
        [HumanMessage(content="x")], rights_memory={"appointing": True})

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "rights_agent"


# ---------------- 兼容与映射 ----------------

def test_old_state_without_queue_field(monkeypatch):
    spy, _ = make_decompose_spy(DECOMPOSED)
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="我头疼")])  # 无 intent_queue 字段

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "symptom_agent"


def test_chat_kind_routes_final_response(monkeypatch):
    spy, _ = make_decompose_spy({
        "intents": [{"kind": "chat", "text": "你好", "priority": 5}],
        "emergency": False, "degraded": False})
    monkeypatch.setattr(sup, "decompose_intents", spy)
    state = _state([HumanMessage(content="你好")])

    cmd = asyncio.run(sup.supervisor_node(state))
    assert cmd.goto == "final_response", "chat 意图交由收尾节点"
