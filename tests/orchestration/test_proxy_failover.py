"""T4：代理包装 failover 测试（spec: llm-failover / design: 选型#1）。

覆盖：SWITCHABLE 当次换候选重试（用户无感）/ 链尽上抛末级 / RETRYABLE 与
FATAL_BIZ 穿透 / set_model 注入 mock 直通（现状语义特征锁定）/ 观察模式行为
与现状一致 / 同步 callable 原样转发。
"""

import asyncio
from unittest import mock

import openai
import pytest
from langchain_core.messages import AIMessage

from core.llm_errors import SWITCHABLE
from model.failover import ProviderConfig, ProviderRegistry
from orchestration import model_provider


def _cfg(name):
    return ProviderConfig(
        name=name, base_url=f"https://{name}", api_key="k",
        model=f"m-{name}", timeout=30.0,
    )


class FailModel:
    """恒抛可切换故障的候选。"""

    def __init__(self, code=404):
        self.code = code
        self.calls = 0

    async def ainvoke(self, msgs, *a, **k):
        self.calls += 1
        response = mock.Mock()
        response.status_code = self.code
        response.headers = {}
        response.text = "Model not exist."
        raise openai.NotFoundError("Model not exist.", response=response, body=None)


class OkModel:
    def __init__(self, tag="ok"):
        self.tag = tag
        self.calls = 0

    async def ainvoke(self, msgs, *a, **k):
        self.calls += 1
        return AIMessage(content=f"reply-{self.tag}")


def _registry(redis, threshold=3, enabled=True, names=("a", "b")):
    return ProviderRegistry(
        chain=[_cfg(n) for n in names], redis=redis,
        threshold=threshold, cooldown=300, enabled=enabled,
    )


@pytest.fixture
def redis():
    from data.redis_client import close_redis, init_redis

    client = init_redis(fake=True)
    yield client
    close_redis()


@pytest.fixture(autouse=True)
def _clean_models():
    model_provider.reset_models()
    yield
    model_provider.reset_models()


# ---------------- SWITCHABLE：当次换候选重试 ----------------

def test_switchable_retries_next_candidate_in_place(redis):
    reg = _registry(redis, threshold=3)
    fail_a, ok_b = FailModel(), OkModel("b")
    reg.inject_model("a", fail_a)
    reg.inject_model("b", ok_b)
    proxy = model_provider._LazyModelProxy(registry=reg)

    result = asyncio.run(proxy.ainvoke(["m"]))

    assert result.content == "reply-b"      # 用户无感拿到备选结果
    assert fail_a.calls == 1                # 主只打了一次（无循环）

    async def _fail_count():
        return await reg._redis.get(f"llm:fo:fail:a")

    assert asyncio.run(_fail_count()) == "1"  # 计数已上报


def test_all_candidates_fail_raises_last(redis):
    reg = _registry(redis, names=("a", "b"), threshold=99)
    reg.inject_model("a", FailModel())
    reg.inject_model("b", FailModel())
    proxy = model_provider._LazyModelProxy(registry=reg)

    with pytest.raises(openai.NotFoundError):
        asyncio.run(proxy.ainvoke(["m"]))


# ---------------- RETRYABLE / FATAL_BIZ：穿透不切换 ----------------

class FlakyModel:
    def __init__(self, exc):
        self.exc = exc

    async def ainvoke(self, msgs, *a, **k):
        raise self.exc


def test_retryable_passes_through_without_failover(redis):
    reg = _registry(redis)
    timeout_exc = openai.APITimeoutError(request=mock.Mock())
    reg.inject_model("a", FlakyModel(timeout_exc))
    ok_b = OkModel("b")
    reg.inject_model("b", ok_b)
    proxy = model_provider._LazyModelProxy(registry=reg)

    with pytest.raises(openai.APITimeoutError):
        asyncio.run(proxy.ainvoke(["m"]))
    assert ok_b.calls == 0  # 未切换（原生重试已在上层消化，穿透）


def test_fatal_biz_passes_through(redis):
    reg = _registry(redis)
    reg.inject_model("a", FlakyModel(RuntimeError("maximum context length exceeded")))
    ok_b = OkModel("b")
    reg.inject_model("b", ok_b)
    proxy = model_provider._LazyModelProxy(registry=reg)

    with pytest.raises(RuntimeError):
        asyncio.run(proxy.ainvoke(["m"]))
    assert ok_b.calls == 0


# ---------------- set_model 注入直通（现状语义特征锁定） ----------------

def test_set_model_mock_bypasses_failover():
    """注入 mock 直通：异常原样上抛，不触发 registry/降级（测试语义不变）。"""
    model_provider.set_model(FailModel())
    proxy = model_provider.get_orch_model()

    with pytest.raises(openai.NotFoundError):
        asyncio.run(proxy.ainvoke(["m"]))


def test_set_model_mock_success_passthrough():
    model_provider.set_model(OkModel("mock"))
    proxy = model_provider.get_orch_model()
    result = asyncio.run(proxy.ainvoke(["m"]))
    assert result.content == "reply-mock"


# ---------------- 观察模式：行为与现状一致 ----------------

def test_observe_mode_raises_without_failover(redis, caplog):
    """观察模式（enabled=False）：SWITCHABLE 原样上抛不重试（=现状）。"""
    import logging

    reg = _registry(redis, enabled=True)
    reg.enabled = False
    reg.inject_model("a", FailModel())
    ok_b = OkModel("b")
    reg.inject_model("b", ok_b)
    proxy = model_provider._LazyModelProxy(registry=reg)

    with caplog.at_level(logging.INFO, logger="yibot.model.failover"):
        with pytest.raises(openai.NotFoundError):
            asyncio.run(proxy.ainvoke(["m"]))
    assert ok_b.calls == 0
    assert any(getattr(r, "event", "") == "would_failover" for r in caplog.records)


# ---------------- 同步 callable：原样转发 ----------------

def test_sync_callable_forwarded_as_is(redis):
    class SyncModel:
        def bind_tools(self, tools):
            return ("bound", tools)

    reg = _registry(redis)
    reg.inject_model("a", SyncModel())
    proxy = model_provider._LazyModelProxy(registry=reg)
    assert proxy.bind_tools(["t"]) == ("bound", ["t"])
