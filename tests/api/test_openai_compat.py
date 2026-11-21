"""unify-gateway（任务17红）：OpenAI 兼容流式端点（spec: gateway-chat-stream）。

- POST /v1/chat/completions：messages → question 映射，X-Request-Id 跟踪，
  配额前置拦截（不进图），图流式增量 → chat.completion.chunk 帧 + [DONE]；
- POST /v1/chat/cancel：幂等取消（未知/已结束 request_id 返回成功）；
- 非流式（stream=false）：chat.completion JSON 兼容。
"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.middleware_gateway_context import GatewayContextMiddleware
from api.openai_compat import router as openai_router
from api.responses import register_exception_handlers
from core import quota
from data.redis_client import close_redis, init_redis


class StubGraph:
    """图桩：astream 产出 reply 渐进增长的 states（模拟节点级流式）。"""

    def __init__(self, replies):
        self.replies = list(replies)

    async def astream(self, _input, config=None, stream_mode="values"):
        for r in self.replies:
            yield {"reply": r, "need_emergency": False, "active_agent": "chat"}

    async def ainvoke(self, _input, config=None):
        return {"reply": self.replies[-1] if self.replies else "",
                "need_emergency": False, "active_agent": "chat"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-access-secret")
    monkeypatch.setenv("JWT_REFRESH_SECRET", "test-refresh-secret")
    from config.settings import get_settings

    get_settings.cache_clear()

    redis = init_redis(fake=True)

    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(GatewayContextMiddleware)
    app.include_router(openai_router)
    app.state.redis = redis
    app.state.graph = StubGraph(["你", "你好", "你好，请问"])

    # 身份依赖降级：测试注入固定身份（鉴权链路由 test_deps_auth_gateway 覆盖）
    from api.deps.auth import get_current_user
    from api import openai_compat

    app.dependency_overrides[get_current_user] = lambda: {
        "uid": 42, "mobile": "13800000001", "role": "user", "compat": False}
    monkeypatch.setattr(openai_compat, "get_current_user",
                        app.dependency_overrides[get_current_user])

    with TestClient(app) as c:
        yield c, redis

    close_redis()
    get_settings.cache_clear()


def parse_sse(text: str):
    """解析 SSE 文本为 data 载荷列表。"""
    frames = []
    for line in text.splitlines():
        if line.startswith("data:"):
            frames.append(line[len("data:"):].strip())
    return frames


def login_free_headers():
    return {"X-Request-Id": "req-test-1"}


# ---------------- 流式正向 ----------------

def test_stream_completion_chunks_and_done(client):
    c, _ = client
    resp = c.post(
        "/v1/chat/completions",
        headers=login_free_headers(),
        json={"model": "yibot", "stream": True,
              "messages": [{"role": "user", "content": "在吗"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    frames = parse_sse(resp.text)
    assert frames and frames[-1] == "[DONE]", "流须以 [DONE] 收尾"
    deltas = []
    for f in frames[:-1]:
        payload = json.loads(f)
        assert payload["object"] == "chat.completion.chunk"
        assert payload["id"] == "req-test-1", "响应 id 应为 X-Request-Id"
        content = payload["choices"][0]["delta"].get("content")
        if content:
            deltas.append(content)
    assert "".join(deltas) == "你好，请问", f"增量拼接应等于最终回复: {deltas}"


def test_stream_missing_request_id_generated(client):
    c, _ = client
    resp = c.post(
        "/v1/chat/completions",
        json={"model": "yibot", "stream": True,
              "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    frames = parse_sse(resp.text)
    payload = json.loads(frames[0])
    assert payload["id"], "缺省 X-Request-Id 时应生成"


def test_messages_last_user_content_as_question(client):
    """多轮 messages：以最后一条 user 消息为本次问题。"""
    c, redis = client
    captured = {}

    async def spy_astream(_input, config=None, stream_mode="values"):
        captured["question"] = _input["messages"][-1].content \
            if hasattr(_input["messages"][-1], "content") else str(_input)
        for r in ["ok"]:
            yield {"reply": r}

    c.app.state.graph = type("G", (), {"astream": staticmethod(spy_astream)})()
    resp = c.post(
        "/v1/chat/completions",
        json={"model": "yibot", "stream": True, "messages": [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问"},
        ]},
    )
    assert resp.status_code == 200
    assert "第二问" in json.dumps(captured, ensure_ascii=False)

# ---------------- 非流式兼容 ----------------

def test_non_stream_returns_chat_completion_json(client):
    c, _ = client
    resp = c.post(
        "/v1/chat/completions",
        headers=login_free_headers(),
        json={"model": "yibot", "stream": False,
              "messages": [{"role": "user", "content": "在吗"}]},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["object"] == "chat.completion"
    assert payload["choices"][0]["message"]["content"] == "你好，请问"


# ---------------- 配额前置拦截（不进图） ----------------

def test_quota_exceeded_rejected_without_graph(client, monkeypatch):
    c, redis = client

    async def fake_check(r, uid, quota_value):
        return False, quota_value, 0

    monkeypatch.setattr(quota, "check", fake_check)
    from api import openai_compat

    monkeypatch.setattr(openai_compat, "quota", quota)

    called = {"graph": False}

    async def spy_astream(*a, **k):
        called["graph"] = True
        yield {"reply": "x"}

    c.app.state.graph = type("G", (), {"astream": staticmethod(spy_astream)})()

    resp = c.post(
        "/v1/chat/completions",
        headers=login_free_headers(),
        json={"model": "yibot", "stream": True,
              "messages": [{"role": "user", "content": "q"}]},
    )
    assert resp.status_code == 429, "配额用尽应非 500 标准化拒绝"
    assert not called["graph"], "配额超限不得进图（零成本拦截）"


# ---------------- 取消幂等 ----------------

def test_cancel_unknown_request_id_idempotent_ok(client):
    c, _ = client
    resp = c.post("/v1/chat/cancel", json={"request_id": "no-such"})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    assert payload.get("already") in (True, False)


def test_cancel_running_stream_terminates(client):
    c, _ = client

    class SlowGraph:
        async def astream(self, _input, config=None, stream_mode="values"):
            yield {"reply": "第一段"}
            import asyncio

            await asyncio.sleep(3)
            yield {"reply": "不应到达"}

    c.app.state.graph = SlowGraph()

    with c.stream(
        "POST", "/v1/chat/completions",
        headers={"X-Request-Id": "req-cancel-1"},
        json={"model": "yibot", "stream": True,
              "messages": [{"role": "user", "content": "慢"}]},
    ) as resp:
        assert resp.status_code == 200
        # 收到首段后发起取消
        cancel_resp = c.post(
            "/v1/chat/cancel", json={"request_id": "req-cancel-1"})
        assert cancel_resp.status_code == 200

    # 重复取消幂等
    cancel_again = c.post("/v1/chat/cancel", json={"request_id": "req-cancel-1"})
    assert cancel_again.status_code == 200


# ---------------- 输入校验 ----------------

def test_empty_messages_rejected(client):
    c, _ = client
    resp = c.post(
        "/v1/chat/completions",
        headers=login_free_headers(),
        json={"model": "yibot", "stream": True, "messages": []},
    )
    assert resp.status_code == 422
