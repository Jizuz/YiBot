"""T5：triage_agent 私有记忆接入测试（spec: agent-private-memory）。

覆盖：3 出口双写（规则 P0 / LLM P0 / P1~P3）/ 消费切私有视图 /
symptom_summary 传递保留 / 二次分诊私有摘要可见。
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from orchestration.model_provider import reset_models, set_model
from orchestration.struct.schemas import TriageResult
from orchestration.sub_agent import triage_agent
from tests.orchestration.test_symptom_private_memory import FakeModel


@pytest.fixture(autouse=True)
def _model():
    fake = FakeModel(text_resp="分诊完成")
    set_model(fake)
    yield fake
    reset_models()


def _triage(urgency="P2", **kw):
    return TriageResult(
        urgency=urgency,
        department="内科",
        alternative_departments=[],
        action_advice="多休息",
        reasoning="症状轻",
        red_flags=[],
        **kw,
    )


def _state(messages, **extra):
    base = {
        "messages": messages,
        "user_id": 1,
        "session_id": "s1",
        "triage_memory": None,
        "symptom_summary": None,
    }
    base.update(extra)
    return base


def _h(c, i):
    return HumanMessage(content=c, id=f"h{i}")


# ---------------- 消费切换：私有视图 + symptom_summary 保留 ----------------

def test_input_uses_private_view_and_keeps_symptom_summary(_model):
    _model.structured_queue = [_triage()]
    state = _state(
        [_h("我头疼低烧", 1)],
        symptom_summary="头疼三天，低烧37.5度",
        triage_memory={"summary": "此前分诊：P2 内科", "messages": []},
    )
    asyncio.run(triage_agent.triage_agent_node(state))
    msgs = _model.calls[0][1]
    system = msgs[0].content
    assert "已采集的症状信息" in system and "37.5" in system   # symptom_summary 保留
    assert "此前分诊记录摘要" in system and "P2 内科" in system  # 私有摘要背景
    assert any("我头疼低烧" in m.content for m in msgs[1:])     # 用户消息在镜


def test_input_excludes_other_agents_replies(_model):
    _model.structured_queue = [_triage()]
    state = _state([
        _h("我头疼", 1),
        AIMessage(content="【education】科普长回复", id="a_edu"),
        _h("两天了", 2),
    ])
    asyncio.run(triage_agent.triage_agent_node(state))
    contents = [m.content for m in _model.calls[0][1]]
    assert not any("科普长回复" in c for c in contents)


# ---------------- 3 出口双写 ----------------

def test_exit_normal_p123_writes_memory(_model):
    _model.structured_queue = [_triage(urgency="P2")]
    state = _state([_h("我头疼", 1)])
    cmd = asyncio.run(triage_agent.triage_agent_node(state))
    assert cmd.goto == "supervisor"
    mem = cmd.update["triage_memory"]
    assert [m.id for m in mem["messages"]] == ["h1", cmd.update["messages"][0].id]


def test_exit_rule_p0_writes_memory(_model):
    """规则层 P0 命中（胸痛）→ emergency 出口也双写。"""
    state = _state([_h("突发胸痛伴大汗", 1)])
    cmd = asyncio.run(triage_agent.triage_agent_node(state))
    assert cmd.goto == "emergency_response"
    assert cmd.update["need_emergency"] is True
    mem = cmd.update["triage_memory"]
    assert mem["messages"][-1].id == cmd.update["messages"][0].id


def test_exit_llm_p0_writes_memory(_model):
    _model.structured_queue = [_triage(urgency="P0")]
    state = _state([_h("喘不上气", 1)])
    cmd = asyncio.run(triage_agent.triage_agent_node(state))
    assert cmd.goto == "emergency_response"
    mem = cmd.update["triage_memory"]
    assert mem["messages"][-1].id == cmd.update["messages"][0].id


# ---------------- 二次分诊：记忆延续（两轮模拟） ----------------

def test_second_triage_sees_history(_model):
    _model.structured_queue = [_triage(urgency="P2"), _triage(urgency="P1")]
    state = _state([_h("我头疼", 1)])
    cmd1 = asyncio.run(triage_agent.triage_agent_node(state))
    # 合并 + 新用户消息（二次问诊）
    state["messages"] = state["messages"] + cmd1.update["messages"] + [_h("现在更疼了", 2)]
    state["triage_memory"] = cmd1.update["triage_memory"]
    asyncio.run(triage_agent.triage_agent_node(state))
    # 第二次输入含私有摘要背景（首轮无摘要、镜像含首轮记录 → 断言镜像延续即可）
    second_msgs = _model.calls[-1][1]
    contents = [m.content for m in second_msgs]
    assert any("我头疼" in c for c in contents)      # 首轮上下文延续
    assert any("更疼了" in c for c in contents)
