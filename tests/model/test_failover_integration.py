"""T8：LLM 容灾集成测试（单实例熔断切换回切链 + 多实例共享视图链）。

场景走真实代理 → registry → fakeredis 全链路（FakeModel 注入候选实例）。
"""

import asyncio
import time
from unittest import mock

import openai
import pytest
from langchain_core.messages import AIMessage

from model.failover import ProviderConfig, ProviderRegistry, _state_key
from orchestration.model_provider import _LazyModelProxy


def _cfg(name):
    return ProviderConfig(
        name=name, base_url=f"https://{name}", api_key="k",
        model=f"m-{name}", timeout=30.0,
    )


def _not_found():
    response = mock.Mock()
    response.status_code = 404
    response.headers = {}
    return openai.NotFoundError("Model not exist.", response=response, body=None)


class Always404:
    def __init__(self):
        self.calls = 0

    async def ainvoke(self, msgs, *a, **k):
        self.calls += 1
        raise _not_found()


class Fine:
    def __init__(self, tag):
        self.tag = tag
        self.calls = 0

    async def ainvoke(self, msgs, *a, **k):
        self.calls += 1
        return AIMessage(content=f"from-{self.tag}")

    def with_structured_output(self, schema):
        class _R:
            async def ainvoke(msgs, *a, **k):  # noqa: N805
                return schema(text="ok")

        return _R()


@pytest.fixture
def redis():
    from data.redis_client import close_redis, init_redis

    client = init_redis(fake=True)
    yield client
    close_redis()


# ---------------- 单实例链：熔断 → 切换 → 冷却期满 → 探测回切 ----------------

def test_single_instance_full_lifecycle(redis):
    from model import probe as probe_mod

    reg = ProviderRegistry(
        chain=[_cfg("main"), _cfg("backup")], redis=redis,
        threshold=3, cooldown=100, enabled=True,
    )
    dead, fine = Always404(), Fine("backup")
    reg.inject_model("main", dead)
    reg.inject_model("backup", fine)
    proxy = _LazyModelProxy(registry=reg)

    async def _ask():
        return await proxy.ainvoke(["m"])

    # 3 次可切换故障（每次当次降级到 backup 成功，用户无感）
    for _ in range(3):
        assert asyncio.run(_ask()).content == "from-backup"

    # 熔断打开：main 不再被调用（后续请求直接走 backup）
    calls_before = dead.calls
    assert asyncio.run(_ask()).content == "from-backup"
    assert dead.calls == calls_before

    # 冷却期满（回拨 opened_at）→ 探测成功 → 回切 main（注入康复实例）
    async def _rewind_and_probe():
        await redis.hset(
            _state_key("main"),
            mapping={"state": "open", "opened_at": str(time.time() - 101)},
        )
        await probe_mod.probe_due(reg)
        return await reg._state_of("main")

    reg.inject_model("main", Fine("main"))  # 主恢复
    assert asyncio.run(_rewind_and_probe()) == "closed"

    async def _current():
        return await reg.current_name()

    assert asyncio.run(_current()) == "main"  # 配置序回切


# ---------------- 多实例链：A 熔断 → B 立即同视图 ----------------

def test_multi_instance_shared_view(redis):
    reg_a = ProviderRegistry(
        chain=[_cfg("main"), _cfg("backup")], redis=redis,
        threshold=2, cooldown=300, enabled=True,
    )
    reg_b = ProviderRegistry(
        chain=[_cfg("main"), _cfg("backup")], redis=redis,
        threshold=2, cooldown=300, enabled=True,
    )
    dead, fine = Always404(), Fine("backup")
    for reg in (reg_a, reg_b):
        reg.inject_model("main", dead)
        reg.inject_model("backup", fine)
    proxy_a = _LazyModelProxy(registry=reg_a)
    proxy_b = _LazyModelProxy(registry=reg_b)

    async def _run():
        # 实例 A 两次故障降级（累计计数 2 → 熔断 main）
        for _ in range(2):
            await proxy_a.ainvoke(["m"])
        # 实例 B：共享态下 main 已 open → 直接走 backup，零次打 main
        calls_before = dead.calls
        result = await proxy_b.ainvoke(["m"])
        return result, dead.calls - calls_before

    result, main_extra_calls = asyncio.run(_run())
    assert result.content == "from-backup"
    assert main_extra_calls == 0  # B 未再打已熔断的 main（多实例一致视图）
