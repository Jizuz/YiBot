"""候选探活与半开探测（llm-failover T6，design: 选型#5）。

- probe_all：启动探活——逐候选文本 ainvoke + structured 冒烟（结构化兼容准入
  门槛），失败候选 mark_unhealthy（复用熔断打开态=不进链）+ llm_provider_unhealthy；
- probe_due：worker 每 tick 调用——扫描 open 候选冷却期满（half_open）→ 抢
  Redis 探测锁（NX，跨实例单飞）→ 单次探测 → 成功 mark_closed / 失败维持 open；
- 探测异常只记日志不抛（worker 永不因候选故障退出）。
"""

import asyncio
import logging
import time

from langchain_core.messages import SystemMessage
from pydantic import BaseModel

from model.failover import HALF_OPEN, OPEN

logger = logging.getLogger("yibot.model.probe")

_PROBE_INTERVAL = 30


class ProbeAck(BaseModel):
    text: str


async def _probe_one(registry, name: str) -> bool:
    """单候选探测：文本 + 结构化冒烟；两者皆通过才算健康。"""
    model = registry.get_model(name)
    try:
        await model.ainvoke([SystemMessage(content="ping")])
        await model.with_structured_output(ProbeAck).ainvoke(
            [SystemMessage(content='请输出 {"text": "pong"}')]
        )
    except Exception as exc:  # noqa: BLE001 - 探测异常不外抛
        logger.info(
            "候选 %s 探测失败: %s", name, exc,
            extra={"event": "llm_probe_result", "provider": name, "ok": False},
        )
        return False
    logger.info(
        "候选 %s 探测成功", name,
        extra={"event": "llm_probe_result", "provider": name, "ok": True},
    )
    return True


async def probe_all(registry) -> None:
    """启动探活：失败候选剔除出链（mark_unhealthy=熔断打开语义）；
    探活成功且当前处于 open/half_open 的候选回写 closed（恢复回切——
    e2e 演练发现的缺口：open 态持久于 Redis，探活成功必须主动恢复）。"""
    for cfg in registry._chain:  # noqa: SLF001 - 同包协作
        name = cfg.name
        ok = await _probe_one(registry, name)
        state = await registry._state_of(name)  # noqa: SLF001
        if not ok:
            await registry.mark_unhealthy(name)
        elif state in (OPEN, HALF_OPEN):
            await registry.mark_closed(name)


async def probe_due(registry) -> None:
    """worker tick：冷却期满（half_open）的候选 → 抢锁单次探测。"""
    now = time.time()
    for cfg in registry._chain:  # noqa: SLF001
        name = cfg.name
        try:
            state = await registry._state_of(name, now=now)  # noqa: SLF001
        except Exception:  # noqa: BLE001 - 状态读失败跳过本 tick
            continue
        if state != HALF_OPEN:
            continue
        if not await registry.acquire_probe_lock(name):
            continue  # 他实例正在探测（跨实例单飞）
        ok = await _probe_one(registry, name)
        if ok:
            await registry.mark_closed(name)


_worker_task: asyncio.Task | None = None


async def _probe_loop(registry, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await probe_due(registry)
        except Exception as exc:  # noqa: BLE001 - worker 永不退出
            logger.warning("探测循环异常: %s", exc,
                           extra={"event": "llm_probe_result", "ok": False})


def start_probe_worker(registry=None, interval: float = _PROBE_INTERVAL) -> None:
    """启动后台探测协程（幂等；lifespan 调用）。registry 未装配时静默不起。"""
    global _worker_task
    if _worker_task is not None and not _worker_task.done():
        return
    if registry is None:
        try:
            from model.failover import get_registry

            registry = get_registry()
        except RuntimeError:
            return  # redis 等依赖未装配（脚本/测试场景）：不起 worker
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # 无事件循环（脚本场景）：不起 worker
    _worker_task = loop.create_task(_probe_loop(registry, interval))


def stop_probe_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        _worker_task = None
