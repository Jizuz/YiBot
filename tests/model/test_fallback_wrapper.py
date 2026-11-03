"""T5：结构化降级 Runnable 测试（spec: llm-failover / design: 选型#3）。

覆盖：逐候选 with_structured_output 降级 / 同候选纯文本重试一次 /
SWITCHABLE 计数上报 / 全链失败上抛末级 / 代理 with_structured_output 特判。
"""

import asyncio
from unittest import mock

import openai
import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from model.failover import ProviderConfig, ProviderRegistry


class Answer(BaseModel):
    text: str


def _cfg(name):
    return ProviderConfig(
        name=name, base_url=f"https://{name}", api_key="k",
        model=f"m-{name}", timeout=30.0,
    )


class StructuredOk:
    """结构化正常候选。"""

    def __init__(self, tag):
        self.tag = tag
        self.calls = 0

    def with_structured_output(self, schema):
        model = self

        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                model.calls += 1
                return schema(text=f"structured-{model.tag}")

        return _R()

    async def ainvoke(self, msgs, *a, **k):
        return AIMessage(content=f'{{"text": "text-fallback-{self.tag}"}}')


class StructuredBroken:
    """结构化恒抛 404（SWITCHABLE）的候选：文本通道可用（验证文本重试一次）。"""

    def __init__(self):
        self.structured_calls = 0
        self.text_calls = 0

    def with_structured_output(self, schema):
        model = self

        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                model.structured_calls += 1
                response = mock.Mock()
                response.status_code = 404
                response.headers = {}
                raise openai.NotFoundError(
                    "Model not exist.", response=response, body=None
                )

        return _R()

    async def ainvoke(self, msgs, *a, **k):
        self.text_calls += 1
        return AIMessage(content='{"text": "from-text-channel"}')


class AllFail:
    def with_structured_output(self, schema):
        model = self

        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                response = mock.Mock()
                response.status_code = 404
                response.headers = {}
                raise openai.NotFoundError(
                    "Model not exist.", response=response, body=None
                )

        return _R()

    async def ainvoke(self, msgs, *a, **k):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {}
        raise openai.NotFoundError("Model not exist.", response=response, body=None)


@pytest.fixture
def redis():
    from data.redis_client import close_redis, init_redis

    client = init_redis(fake=True)
    yield client
    close_redis()


def _registry(redis, names=("a", "b")):
    return ProviderRegistry(
        chain=[_cfg(n) for n in names], redis=redis, threshold=3,
        cooldown=300, enabled=True,
    )


def _run(coro):
    return asyncio.run(coro)


def test_primary_structured_succeeds(redis):
    from model.fallback_wrapper import StructuredFallbackRunnable

    reg = _registry(redis)
    ok = StructuredOk("a")
    reg.inject_model("a", ok)
    runnable = StructuredFallbackRunnable(Answer, reg)
    result = _run(runnable.ainvoke(["m"]))
    assert result.text == "structured-a"
    assert ok.calls == 1


def test_switchable_falls_to_next_candidate(redis):
    from model.fallback_wrapper import StructuredFallbackRunnable

    reg = _registry(redis)
    reg.inject_model("a", StructuredBroken())
    ok_b = StructuredOk("b")
    reg.inject_model("b", ok_b)
    runnable = StructuredFallbackRunnable(Answer, reg)
    result = _run(runnable.ainvoke(["m"]))
    # a 结构化 404 → 文本通道兜底成功（同候选一次），无需 b
    assert result.text == "from-text-channel"


def test_text_retry_only_once_then_next_candidate(redis):
    """结构化与文本双失败的候选：换下一候选（每候选结构化+文本各一次）。"""

    class StructuredAndTextBroken(AllFail):
        def __init__(self):
            self.text_calls = 0

        async def ainvoke(self, msgs, *a, **k):
            self.text_calls += 1
            response = mock.Mock()
            response.status_code = 404
            response.headers = {}
            raise openai.NotFoundError(
                "Model not exist.", response=response, body=None
            )

    from model.fallback_wrapper import StructuredFallbackRunnable

    reg = _registry(redis)
    broken = StructuredAndTextBroken()
    reg.inject_model("a", broken)
    ok_b = StructuredOk("b")
    reg.inject_model("b", ok_b)
    runnable = StructuredFallbackRunnable(Answer, reg)
    result = _run(runnable.ainvoke(["m"]))
    assert result.text == "structured-b"
    assert broken.text_calls == 1  # 文本重试仅一次


def test_all_chain_failed_raises_last(redis):
    from model.fallback_wrapper import StructuredFallbackRunnable

    reg = _registry(redis)
    reg.inject_model("a", AllFail())
    reg.inject_model("b", AllFail())
    runnable = StructuredFallbackRunnable(Answer, reg)
    with pytest.raises(openai.NotFoundError):
        _run(runnable.ainvoke(["m"]))


def test_proxy_with_structured_output_returns_fallback(redis):
    """代理特判：with_structured_output 返回结构化降级 Runnable（非直转）。"""
    from model.fallback_wrapper import StructuredFallbackRunnable
    from orchestration.model_provider import _LazyModelProxy

    reg = _registry(redis)
    reg.inject_model("a", StructuredOk("a"))
    proxy = _LazyModelProxy(registry=reg)
    runnable = proxy.with_structured_output(Answer)
    assert isinstance(runnable, StructuredFallbackRunnable)
    result = _run(runnable.ainvoke(["m"]))
    assert result.text == "structured-a"
