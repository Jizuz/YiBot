"""T4：symptom_agent 私有记忆接入测试（spec: agent-private-memory）。

覆盖：3 出口双写 / 消费切私有视图（不含他 Agent 回复）/ 两轮模拟记忆延续 /
symptom_summary 产出不变 / 硬上限与判断器输入私有化。
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from orchestration.model_provider import get_model, reset_models, set_model
from orchestration.struct.schemas import CollectionStatus
from orchestration.sub_agent import symptom_agent


class FakeModel:
    """可编程双通道：ainvoke 文本 / with_structured_output 按队列返回。"""

    def __init__(self, text_resp="追问：头疼的位置？", structured=None):
        self.text_resp = text_resp
        self.structured_queue = list(structured or [])
        self.calls = []          # (kind, msgs)
        self.text_calls = []

    async def ainvoke(self, msgs, *a, **k):
        self.calls.append(("text", msgs))
        self.text_calls.append(msgs)
        return AIMessage(content=self.text_resp)

    def with_structured_output(self, schema):
        model = self

        class _Runner:
            async def ainvoke(self, msgs, *a, **k):
                model.calls.append(("structured", msgs))
                if not model.structured_queue:
                    raise AssertionError("structured 队列耗尽")
                return model.structured_queue.pop(0)

        return _Runner()


@pytest.fixture(autouse=True)
def _model():
    fake = FakeModel()
    set_model(fake)
    yield fake
    reset_models()


def _state(messages, **extra):
    base = {
        "messages": messages,
        "user_id": 1,
        "session_id": "s1",
        "agent_turn_count": 0,
        "symptom_memory": None,
    }
    base.update(extra)
    return base


def _h(content, i):
    return HumanMessage(content=content, id=f"h{i}")


# ---------------- 消费切换：私有视图 ----------------

def test_asking_input_excludes_other_agents_replies(_model):
    state = _state([
        _h("我头疼", 1),
        AIMessage(content="【其他Agent】科普长回复", id="a_edu"),  # 他 Agent 回复
        _h("还发烧", 2),
    ])
    cmd = asyncio.run(symptom_agent.symptom_agent_node(state))
    assert cmd.goto == "__end__" or cmd.goto == "supervisor"
    ask_msgs = _model.text_calls[0]
    # 输入含全部用户消息、不含他 Agent 回复
    contents = [m.content for m in ask_msgs]
    assert any("我头疼" in c for c in contents)
    assert any("还发烧" in c for c in contents)
    assert not any("科普长回复" in c for c in contents)
    # 首条 System 含主 prompt
    assert "症状" in ask_msgs[0].content


def test_asking_input_includes_private_summary_background(_model):
    state = _state(
        [_h("继续说", 1)],
        symptom_memory={"summary": "此前已采集：头疼三天、低烧", "messages": []},
    )
    asyncio.run(symptom_agent.symptom_agent_node(state))
    system = _model.text_calls[0][0].content
    assert "此前症状采集记录摘要" in system
    assert "头疼三天" in system


# ---------------- 3 出口双写 ----------------

def test_exit_ask_writes_memory(_model):
    _model.structured_queue = [
        CollectionStatus(decision="continue", next_question="哪里疼？", reason="r"),
    ]
    state = _state([_h("我头疼", 1)])
    cmd = asyncio.run(symptom_agent.symptom_agent_node(state))
    assert cmd.goto == "__end__"
    mem = cmd.update["symptom_memory"]
    assert mem is not None
    assert [m.id for m in mem["messages"]] == ["h1", cmd.update["messages"][0].id]


def test_exit_complete_writes_memory_and_summary(_model):
    _model.structured_queue = [
        CollectionStatus(decision="summarize", reason="r"),
    ]
    state = _state([_h("我头疼", 1)])
    cmd = asyncio.run(symptom_agent.symptom_agent_node(state))
    assert cmd.goto == "supervisor"
    assert cmd.update["symptom_memory"]["messages"][-1].id == cmd.update["messages"][0].id
    assert cmd.update["pending_triage"] is True
    assert cmd.update["symptom_summary"] == _model.text_resp


def test_exit_hard_limit_writes_memory(_model):
    _model.text_resp = "采集完成总结"
    state = _state([_h("我头疼", 1)], agent_turn_count=3)
    cmd = asyncio.run(symptom_agent.symptom_agent_node(state))
    assert cmd.goto == "supervisor"
    assert cmd.update["symptom_memory"]["messages"][-1].id == cmd.update["messages"][0].id
    assert cmd.update["symptom_summary"] == "采集完成总结"
    # 硬上限总结输入也是私有视图
    contents = [m.content for m in _model.text_calls[0]]
    assert any("我头疼" in c for c in contents)


# ---------------- 判断器输入私有化 ----------------

def test_judge_input_uses_private_view(_model):
    _model.structured_queue = [
        CollectionStatus(decision="continue", next_question="哪里疼？", reason="r"),
    ]
    state = _state([
        _h("我头疼", 1),
        AIMessage(content="【其他Agent】无关回复", id="a_x"),
        _h("两天了", 2),
    ])
    asyncio.run(symptom_agent.symptom_agent_node(state))
    structured_msgs = next(m for kind, m in _model.calls if kind == "structured")
    contents = [m.content for m in structured_msgs]
    assert not any("无关回复" in c for c in contents)


# ---------------- 两轮模拟：记忆延续 ----------------

def test_two_round_memory_continuity(_model):
    _model.structured_queue = [
        CollectionStatus(decision="continue", next_question="哪里疼？", reason="r"),
        CollectionStatus(decision="continue", next_question="多久了？", reason="r"),
    ]
    # 第一轮
    state = _state([_h("我头疼", 1)])
    cmd1 = asyncio.run(symptom_agent.symptom_agent_node(state))
    # 模拟 Checkpointer 合并 update（消息与记忆槽）
    state["messages"] = state["messages"] + cmd1.update["messages"]
    state["symptom_memory"] = cmd1.update["symptom_memory"]
    state["agent_turn_count"] = cmd1.update["agent_turn_count"]
    # 用户回复，第二轮
    state["messages"] = state["messages"] + [_h("两天了", 2)]
    _model.text_resp = "追问：疼痛性质？"
    cmd2 = asyncio.run(symptom_agent.symptom_agent_node(state))

    mem2 = cmd2.update["symptom_memory"]
    ids = [m.id for m in mem2["messages"]]
    assert "h1" in ids and "h2" in ids       # 用户消息延续
    assert cmd1.update["messages"][0].id in ids  # 上一轮追问延续
    # 第二轮输入含第一轮上下文（断点续问）
    contents = [m.content for m in _model.text_calls[-1]]
    assert any("我头疼" in c for c in contents)
