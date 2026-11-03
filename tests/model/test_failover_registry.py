"""T3：Redis 共享熔断注册表测试（spec: llm-failover / design: 存储设计）。

覆盖：三键设计（state hash/fail INCR/probe NX，全带 TTL）/ 三态迁移 /
healthy_chain 按配置序推导 / 跨实例共享视图 / Redis 不可达进程内降级兜底 /
snapshot 无密钥 / 观察模式。
"""

import asyncio
import time

import pytest

from model.failover import (
    CLOSED,
    OPEN,
    ProviderConfig,
    ProviderRegistry,
    _fail_key,
    _state_key,
)


def _cfg(name, model="m"):
    return ProviderConfig(
        name=name, base_url=f"https://{name}", api_key=f"k-{name}",
        model=model, timeout=30.0,
    )


@pytest.fixture
def redis():
    from data.redis_client import close_redis, init_redis

    client = init_redis(fake=True)
    yield client
    close_redis()


def _registry(redis, names=("a", "b"), threshold=3, cooldown=300, enabled=True):
    return ProviderRegistry(
        chain=[_cfg(n) for n in names],
        redis=redis,
        threshold=threshold,
        cooldown=cooldown,
        enabled=enabled,
    )


# ---------------- 三态迁移 ----------------

def test_report_failure_to_threshold_opens_circuit(redis):
    reg = _registry(redis, threshold=3)

    async def _run():
        await reg.report_failure("a", "switchable")
        await reg.report_failure("a", "switchable")
        assert await reg._state_of("a") == CLOSED  # 未达阈值
        await reg.report_failure("a", "switchable")  # 第3次 → open
        return await reg._state_of("a")

    assert asyncio.run(_run()) == OPEN


def test_report_success_resets_consecutive_count(redis):
    reg = _registry(redis, threshold=3)

    async def _run():
        await reg.report_failure("a", "switchable")
        await reg.report_failure("a", "switchable")
        await reg.report_success("a")               # 成功重置
        await reg.report_failure("a", "switchable")
        return await reg._state_of("a")

    assert asyncio.run(_run()) == CLOSED  # 计数被重置，1 次不熔断


def test_non_switchable_failure_not_counted(redis):
    reg = _registry(redis, threshold=1)  # 阈值1：任何计数即熔断

    async def _run():
        await reg.report_failure("a", "retryable")
        await reg.report_failure("a", "fatal_biz")
        return await reg._state_of("a")

    assert asyncio.run(_run()) == CLOSED  # RETRYABLE/FATAL 不计数


def test_cooldown_elapsed_reports_half_open(redis):
    reg = _registry(redis, threshold=1, cooldown=100)

    async def _run():
        await reg.report_failure("a", "switchable")
        assert await reg._state_of("a", now=time.time()) == OPEN
        return await reg._state_of("a", now=time.time() + 101)  # 冷却期满

    assert asyncio.run(_run()) == "half_open"


def test_mark_closed_recovers(redis):
    """探测成功回写 → 回 closed（按配置序回切依据）。"""
    reg = _registry(redis, threshold=1)

    async def _run():
        await reg.report_failure("a", "switchable")
        await reg.mark_closed("a")
        return await reg._state_of("a")

    assert asyncio.run(_run()) == CLOSED


# ---------------- healthy_chain / current 推导 ----------------

def test_healthy_chain_skips_open_and_keeps_order(redis):
    reg = _registry(redis, names=("a", "b", "c"), threshold=1)

    async def _run():
        await reg.report_failure("a", "switchable")  # a 熔断
        names = [n async for n in reg.healthy_chain_names()]
        current = await reg.current_name()
        return names, current

    names, current = asyncio.run(_run())
    assert names == ["b", "c"]      # 跳过 open，保配置序
    assert current == "b"


def test_all_open_falls_back_to_first(redis):
    """全 open：链兜底返回首位（比直接全失败好，spec 末级兜底语义）。"""
    reg = _registry(redis, names=("a", "b"), threshold=1)

    async def _run():
        await reg.report_failure("a", "switchable")
        await reg.report_failure("b", "switchable")
        return [n async for n in reg.healthy_chain_names()], await reg.current_name()

    names, current = asyncio.run(_run())
    assert names == ["a"] and current == "a"


# ---------------- 跨实例共享视图（多实例核心） ----------------

def test_two_registries_share_state_via_same_redis(redis):
    """实例 A 熔断主后，实例 B 立即读到相同状态不打主（多实例一致视图）。"""
    reg_a = _registry(redis, threshold=2)
    reg_b = _registry(redis, threshold=2)

    async def _run():
        await reg_a.report_failure("a", "switchable")
        await reg_a.report_failure("a", "switchable")  # A 熔断 a
        return (
            await reg_b.current_name(),                      # B 立即切 b
            [n async for n in reg_b.healthy_chain_names()],  # B 的链不含 a
        )

    current_b, chain_b = asyncio.run(_run())
    assert current_b == "b" and "a" not in chain_b


def test_probe_lock_single_flight_cross_instance(redis):
    reg_a = _registry(redis)
    reg_b = _registry(redis)

    async def _run():
        got_a = await reg_a.acquire_probe_lock("a")
        got_b = await reg_b.acquire_probe_lock("a")  # 同库第二实例抢不到
        return got_a, got_b

    assert asyncio.run(_run()) == (True, False)


# ---------------- 键设计与 TTL ----------------

def test_state_key_has_ttl(redis):
    reg = _registry(redis, threshold=1, cooldown=100)

    async def _run():
        await reg.report_failure("a", "switchable")
        ttl = await redis.ttl(_state_key("a"))
        fail_ttl = await redis.ttl(_fail_key("a"))
        return ttl, fail_ttl

    state_ttl, fail_ttl = asyncio.run(_run())
    assert 0 < state_ttl <= 200   # 冷却×2 自愈
    assert 0 < fail_ttl <= 200


# ---------------- Redis 不可达降级 ----------------

class FailingRedis:
    def __getattr__(self, name):
        async def _fail(*a, **k):
            raise ConnectionError("redis down")
        return _fail


def test_redis_unreachable_degrades_to_local_mirror():
    reg = ProviderRegistry(
        chain=[_cfg("a"), _cfg("b")], redis=FailingRedis(),
        threshold=2, cooldown=300, enabled=True,
    )

    async def _run():
        await reg.report_failure("a", "switchable")
        await reg.report_failure("a", "switchable")  # 本地镜像熔断
        return await reg.current_name()

    current = asyncio.run(_run())
    assert current == "b"  # 降级兜底仍完成切换


def test_redis_unreachable_logs_degraded_event(caplog):
    import logging

    reg = ProviderRegistry(
        chain=[_cfg("a")], redis=FailingRedis(), threshold=2, cooldown=300,
    )
    with caplog.at_level(logging.WARNING, logger="yibot.model.failover"):
        asyncio.run(reg.report_failure("a", "switchable"))
    assert any(
        getattr(r, "event", "") == "llm_fo_redis_degraded"
        for r in caplog.records
    )


# ---------------- snapshot 与观察模式 ----------------

def test_snapshot_has_no_secrets(redis):
    reg = _registry(redis, names=("a",))
    snapshot = asyncio.run(reg.snapshot())
    assert snapshot[0]["name"] == "a"
    assert snapshot[0]["model"] == "m"
    assert "api_key" not in str(snapshot) and "k-a" not in str(snapshot)


def test_observe_mode_does_not_change_state(redis, caplog):
    """观察模式：只记 would_failover，不动状态（spec 兼容规则）。"""
    import logging

    reg = _registry(redis, threshold=1, enabled=False)
    with caplog.at_level(logging.INFO, logger="yibot.model.failover"):
        asyncio.run(reg.report_failure("a", "switchable"))
    assert any(
        getattr(r, "event", "") == "would_failover" for r in caplog.records
    )

    async def _state():
        return await reg._state_of("a")

    assert asyncio.run(_state()) == CLOSED  # 状态未被改变

