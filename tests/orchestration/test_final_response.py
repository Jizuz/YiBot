"""multi-intent-orchestration（任务5红）：拆解 Prompt 正式化 + 聚合出口。

- DECOMPOSE_PROMPT 存在且约束完备（白名单枚举/优先级语义/急症标记/不得编造）；
- decompose_intents 使用正式 prompt；
- final_response 分段指令 + 队列预告（模板拼接，队列非空才出现）；
- /chat/agent 响应追加 pending_intents 观测字段。
"""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from orchestration.prompts.supervisor import DECOMPOSE_PROMPT
from orchestration import supervisor as sup


# ---------------- 拆解 Prompt 正式化 ----------------

def test_decompose_prompt_contains_constraints():
    assert "symptom" in DECOMPOSE_PROMPT and "weather" in DECOMPOSE_PROMPT, \
        "须枚举白名单意图域"
    assert "priority" in DECOMPOSE_PROMPT, "须定义优先级语义"
    assert "emergency" in DECOMPOSE_PROMPT, "须要求急症标记"
    assert "编造" in DECOMPOSE_PROMPT or "虚构" in DECOMPOSE_PROMPT, "须约束不得编造意图"


def test_decompose_uses_formal_prompt():
    captured = {}

    class _Stub:

        async def __call__(self, messages):
            captured["system"] = messages[0].content
            from orchestration.struct.schemas import MultiIntentDecision, IntentItem

            return MultiIntentDecision(
                intents=[IntentItem(kind="chat", text="x", priority=5)],
                reason="r")

    asyncio.run(sup.decompose_intents("你好", model=_Stub()))
    assert captured["system"] == DECOMPOSE_PROMPT, "拆解须使用正式 DECOMPOSE_PROMPT"


# ---------------- final_response 队列预告 ----------------

@pytest.fixture
def final_model():
    from orchestration.model_provider import reset_models, set_model

    class _M:
        def __init__(self):
            self.text = "本轮处理完成"

        async def ainvoke(self, msgs, *a, **k):
            return AIMessage(content=self.text)

    m = _M()
    set_model(m)
    yield m
    reset_models()


def _state(**extra):
    base = {
        "messages": [HumanMessage(content="q"), AIMessage(content="a")],
        "user_id": 1, "session_id": "s1", "agent_turn_count": 0,
    }
    base.update(extra)
    return base


def test_final_response_appends_preview_when_queue_nonempty(final_model):
    state = _state(intent_queue=[
        {"kind": "rights", "text": "约洁牙", "priority": 3},
        {"kind": "weather", "text": "天气", "priority": 6}])
    result = asyncio.run(sup.final_response_node(state))
    content = result["messages"][0].content
    assert "接下来" in content, "队列非空须附预告"
    assert "预约" in content or "rights" in content, "预告列出剩余意图"


def test_final_response_no_preview_when_queue_empty(final_model):
    result = asyncio.run(sup.final_response_node(_state()))
    assert "接下来" not in result["messages"][0].content


# ---------------- /chat/agent 响应 pending_intents 字段 ----------------

def test_chat_agent_response_contains_pending_intents():
    from api.deps.auth import get_current_user
    from api.chat import router as chat_router
    from api.responses import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(chat_router)
    app.dependency_overrides[get_current_user] = lambda: {
        "uid": 42, "mobile": "13800000001", "role": "user", "compat": False}

    class _Graph:
        async def ainvoke(self, _input, config=None):
            return {
                "messages": [HumanMessage(content="q"), AIMessage(content="答")],
                "need_emergency": False, "active_agent": "symptom_agent",
                "intent_queue": [{"kind": "weather", "text": "天气", "priority": 6}],
            }

    from data.redis_client import close_redis, init_redis

    app.state.redis = init_redis(fake=True)
    app.state.graph = _Graph()
    with TestClient(app) as client:
        resp = client.get("/chat/agent", params={"question": "q", "session_id": "s"})
    close_redis()

    assert resp.status_code == 200
    payload = resp.json()
    data = payload.get("data", payload)
    assert data.get("pending_intents") == ["weather"], "响应须追加剩余意图字段"
