"""T6：education_agent 私有记忆接入测试（spec: agent-private-memory）。

覆盖：4 出口双写（越界正则 / 检索未覆盖 / 需就医 / 正常）/ 消费切私有视图 /
检索 query 行为不变 / 分组分析输入私有化 / handoff 回复入镜。
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from orchestration.model_provider import reset_models, set_model
from orchestration.struct.schemas import EducationResult, KBSearchPlan
from orchestration.sub_agent import education_agent
from tests.orchestration.test_symptom_private_memory import FakeModel


def _edu(answer="高血压需低盐饮食", needs_medical_attention=False, follow_up_hint=None, **kw):
    return EducationResult(
        answer=answer, sources=["指南"], out_of_scope=False,
        needs_medical_attention=needs_medical_attention,
        follow_up_hint=follow_up_hint, **kw,
    )


def _plan(doc_group="cardio_health"):
    return KBSearchPlan(doc_group="cardio_health", reason="心血管问题") if doc_group else \
        KBSearchPlan(doc_group="unknown", reason="不确定")


@pytest.fixture(autouse=True)
def _model():
    fake = FakeModel(text_resp="科普回复")
    set_model(fake)
    yield fake
    reset_models()


@pytest.fixture
def mcp_hit(monkeypatch):
    """mock MCP 检索命中：记录 query/doc_group。"""
    calls = []

    async def _fake(query, doc_group=None):
        calls.append({"query": query, "doc_group": doc_group})
        return "【检索资料】高血压防治要点……"

    monkeypatch.setattr(education_agent, "_search_kb_via_mcp", _fake)
    return calls


def _state(messages, **extra):
    base = {
        "messages": messages, "user_id": 1, "session_id": "s1",
        "education_memory": None,
    }
    base.update(extra)
    return base


def _h(c, i):
    return HumanMessage(content=c, id=f"h{i}")


# ---------------- 消费切换：私有视图 + query 行为不变 ----------------

def test_generation_input_private_view_and_query_unchanged(_model, mcp_hit):
    _model.structured_queue = [_plan(), _edu()]
    state = _state([
        _h("高血压吃什么好", 1),
        AIMessage(content="【symptom】采集追问回复", id="a_sym"),
        _h("还有糖尿病呢", 2),
    ], education_memory={"summary": "已推荐过：低盐饮食要点", "messages": []})
    asyncio.run(education_agent.education_agent_node(state))

    # 检索 query 仍取主信箱最后一条用户消息（行为不变）
    assert mcp_hit[0]["query"] == "还有糖尿病呢"
    # 生成输入：含私有摘要背景与用户消息、不含他 Agent 回复
    gen_msgs = _model.calls[-1][1]
    contents = [m.content for m in gen_msgs]
    assert any("已推荐过：低盐饮食要点" in c for c in contents)
    assert any("高血压吃什么好" in c for c in contents)
    assert not any("采集追问回复" in c for c in contents)


def test_group_analysis_uses_private_view(_model, mcp_hit):
    _model.structured_queue = [_plan(), _edu()]
    state = _state([
        _h("问科普", 1),
        AIMessage(content="【triage】分诊回复", id="a_tri"),
        _h("心血管饮食", 2),
    ])
    asyncio.run(education_agent.education_agent_node(state))
    group_msgs = _model.calls[0][1]  # 第一个 structured 调用 = 分组分析
    contents = [m.content for m in group_msgs]
    assert not any("分诊回复" in c for c in contents)
    assert any("心血管饮食" in c for c in contents)


# ---------------- 4 出口双写 ----------------

def test_exit_normal_writes_memory(_model, mcp_hit):
    _model.structured_queue = [_plan(), _edu()]
    state = _state([_h("高血压吃什么好", 1)])
    cmd = asyncio.run(education_agent.education_agent_node(state))
    assert cmd.goto == "supervisor"
    mem = cmd.update["education_memory"]
    assert [m.id for m in mem["messages"]] == ["h1", cmd.update["messages"][0].id]


def test_exit_out_of_scope_regex_writes_memory(_model):
    """越界正则前置出口（不检索不生成）也双写。"""
    state = _state([_h("帮我开药，我要降压药", 1)])  # 命中越界正则 (给我|帮我).*(开药|处方|剂量)
    cmd = asyncio.run(education_agent.education_agent_node(state))
    assert cmd.goto == "supervisor" and cmd.update["pending_symptom_collect"] is True
    mem = cmd.update["education_memory"]
    assert mem["messages"][-1].id == cmd.update["messages"][0].id


def test_exit_no_cover_handoff_writes_memory(_model, monkeypatch):
    """MCP 检索未命中 → handoff 出口双写（handoff 回复入镜）。

    知识库检索仅走 MCP search_knowledge_base（HolaRAG 权威源）：
    未命中 / 不可用一律转接采集->分诊链路，不降级本地检索、不编造。
    """
    _model.structured_queue = [_plan()]

    async def _miss(query, doc_group=None):
        return None

    monkeypatch.setattr(education_agent, "_search_kb_via_mcp", _miss)

    state = _state([_h("某个冷门健康问题", 1)])
    cmd = asyncio.run(education_agent.education_agent_node(state))
    assert cmd.update["pending_symptom_collect"] is True
    mem = cmd.update["education_memory"]
    assert mem["messages"][-1].id == cmd.update["messages"][0].id


def test_local_rag_fallback_removed():
    """本地 RAG 降级已删除：education_agent 不得再暴露本地检索器。"""
    assert not hasattr(education_agent, "_get_retriever")
    assert not hasattr(education_agent, "_retriever_instance")
    assert not hasattr(education_agent, "HybridRetriever")
    assert not hasattr(education_agent, "format_retrieved_context")


def test_exit_needs_attention_handoff_writes_memory(_model, mcp_hit):
    _model.structured_queue = [_plan(), _edu(needs_medical_attention=True, follow_up_hint="请就医")]
    state = _state([_h("我胸口偶尔刺痛", 1)])
    cmd = asyncio.run(education_agent.education_agent_node(state))
    assert cmd.update["pending_symptom_collect"] is True
    mem = cmd.update["education_memory"]
    assert mem["messages"][-1].id == cmd.update["messages"][0].id
    assert "科普回复" in cmd.update["messages"][0].content or "就医" in cmd.update["messages"][0].content


# ---------------- 两轮模拟：不重复推记忆延续 ----------------

def test_two_round_memory_continuity(_model, mcp_hit):
    _model.structured_queue = [_plan(), _edu(), _plan(), _edu(answer="糖尿病饮食要点")]
    state = _state([_h("高血压吃什么好", 1)])
    cmd1 = asyncio.run(education_agent.education_agent_node(state))
    state["messages"] = state["messages"] + cmd1.update["messages"] + [_h("糖尿病呢", 2)]
    state["education_memory"] = cmd1.update["education_memory"]
    cmd2 = asyncio.run(education_agent.education_agent_node(state))
    mem2 = cmd2.update["education_memory"]
    ids = [m.id for m in mem2["messages"]]
    assert "h1" in ids and "h2" in ids
    assert cmd1.update["messages"][0].id in ids
