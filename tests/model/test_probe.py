"""T6：探活测试（spec: llm-failover / design: 选型#5）。

覆盖：启动探活准入（文本+结构化冒烟，失败剔除）/ 半开探测 NX 单飞 /
探测异常只记日志 / worker 启停对称。
"""

import asyncio
import time
from unittest import mock

import openai
import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from model import probe as probe_mod
from model.failover import OPEN, ProviderConfig, ProviderRegistry


class ProbeResult(BaseModel):
    text: str


def _cfg(name):
    return ProviderConfig(
        name=name, base_url=f"https://{name}", api_key="k",
        model=f"m-{name}", timeout=30.0,
    )


class HealthyModel:
    async def ainvoke(self, msgs, *a, **k):
        return AIMessage(content="pong")

    def with_structured_output(self, schema):
        model = self

        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                return schema(text="ok")

        return _R()


class TextOkStructuredBroken:
    """文本通、结构化挂——冒烟失败应剔除（结构化兼容准入门槛）。"""

    async def ainvoke(self, msgs, *a, **k):
        return AIMessage(content="pong")

    def with_structured_output(self, schema):
        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                raise RuntimeError("no function calling support")

        return _R()


class DeadModel:
    async def ainvoke(self, msgs, *a, **k):
        response = mock.Mock()
        response.status_code = 404
        response.headers = {}
        raise openai.NotFoundError("down", response=response, body=None)

    def with_structured_output(self, schema):
        return self


@pytest.fixture
def redis():
    from data.redis_client import close_redis, init_redis

    client = init_redis(fake=True)
    yield client
    close_redis()


@pytest.fixture(autouse=True)
def _stop_worker():
    yield
    probe_mod.stop_probe_worker()


def _registry(redis, names=("a", "b"), cooldown=300):
    return ProviderRegistry(
        chain=[_cfg(n) for n in names], redis=redis, threshold=1,
        cooldown=cooldown, enabled=True,
    )


def test_probe_all_admits_healthy_and_excludes_broken(redis):
    reg = _registry(redis)
    reg.inject_model("a", HealthyModel())
    reg.inject_model("b", TextOkStructuredBroken())

    async def _run():
        await probe_mod.probe_all(reg)
        return [n async for n in reg.healthy_chain_names()]

    chain = asyncio.run(_run())
    assert chain == ["a"]  # 结构化冒烟失败的 b 不进链

    async def _state():
        return await reg._state_of("b")

    assert asyncio.run(_state()) == OPEN  # 剔除=熔断打开（复用状态机）


def test_probe_all_recovers_open_candidate(redis):
    """探活成功且当前 open 的候选：回写 closed（恢复回切，e2e 演练发现缺口）。"""
    from model import probe as probe_mod

    reg = _registry(redis, names=("a",), cooldown=300)
    reg.inject_model("a", HealthyModel())

    async def _run():
        await reg.report_failure("a", "switchable")  # 熔断
        await probe_mod.probe_all(reg)                 # 探活成功 → 应恢复
        return await reg._state_of("a"), await reg.current_name()

    state, current = asyncio.run(_run())
    assert state == "closed" and current == "a"


def test_probe_all_logs_unhealthy_event(redis, caplog):
    import logging

    reg = _registry(redis, names=("a",))
    reg.inject_model("a", DeadModel())
    with caplog.at_level(logging.WARNING, logger="yibot.model.probe"):
        asyncio.run(probe_mod.probe_all(reg))
    assert any(
        getattr(r, "event", "") == "llm_provider_unhealthy"
        for r in caplog.records
    )


def test_probe_due_half_open_recovers_via_lock(redis):
    """冷却期满的 open 候选：抢锁探测成功 → mark_closed 恢复。"""
    reg = _registry(redis, names=("a",), cooldown=100)
    reg.inject_model("a", HealthyModel())

    async def _run():
        await reg.report_failure("a", "switchable")  # 熔断
        # 模拟冷却期满：直接把 opened_at 回拨
        from model.failover import _state_key

        await reg._redis.hset(
            _state_key("a"),
            mapping={"state": "open", "opened_at": str(time.time() - 101)},
        )
        await probe_mod.probe_due(reg)
        return await reg._state_of("a")

    assert asyncio.run(_run()) == "closed"


def test_probe_due_respects_cross_instance_lock(redis):
    """锁被他人持有时不重复探测（单飞语义）。"""
    reg = _registry(redis, names=("a",), cooldown=100)
    reg.inject_model("a", HealthyModel())
    probe_calls = []

    original = probe_mod._probe_one

    async def _spy(r, name):
        probe_calls.append(name)
        return await original(r, name)

    probe_mod._probe_one = _spy
    try:
        async def _run():
            from model.failover import _state_key

            await reg._redis.hset(
                _state_key("a"),
                mapping={"state": "open", "opened_at": str(time.time() - 101)},
            )
            await reg._redis.set("llm:fo:probe:a", "1", ex=60, nx=True)  # 他实例持锁
            await probe_mod.probe_due(reg)
            return await reg._state_of("a")

        # 锁被占：不探测，状态维持时间推导态（冷却已期满 → half_open）
        assert asyncio.run(_run()) == "half_open"
        assert probe_calls == []
    finally:
        probe_mod._probe_one = original


def test_probe_exception_only_logs(redis, caplog):
    """探测过程异常：只记日志不抛（worker 不退出）。"""
    import logging

    reg = _registry(redis, names=("a",), cooldown=100)

    class ExplodingModel:
        async def ainvoke(self, msgs, *a, **k):
            raise RuntimeError("probe explode")

        def with_structured_output(self, schema):
            return self

    reg.inject_model("a", ExplodingModel())
    with caplog.at_level(logging.INFO, logger="yibot.model.probe"):
        asyncio.run(probe_mod.probe_all(reg))  # 不抛即通过
    assert any(
        getattr(r, "event", "") == "llm_probe_result" for r in caplog.records
    )


def test_worker_start_stop_idempotent():
    probe_mod.start_probe_worker(interval=3600)  # 长间隔避免真跑
    probe_mod.start_probe_worker()               # 幂等
    probe_mod.stop_probe_worker()
    probe_mod.stop_probe_worker()                # 幂等
