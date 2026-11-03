"""LLM 候选链与共享熔断注册表（llm-failover）。

本模块（T2 部分）：ProviderConfig 候选配置模型 + parse_providers 配置解析
（JSON 候选链 / 回退 GLM_* 单候选）；T3 增补 Redis 共享 ProviderRegistry。
"""

import json
import logging

from pydantic import BaseModel

logger = logging.getLogger("yibot.model.failover")


class ProviderConfig(BaseModel):
    """候选 Provider 配置（design: 接口契约）。"""

    name: str
    base_url: str
    api_key: str
    model: str
    timeout: float = 60.0


def parse_providers(settings) -> list[ProviderConfig]:
    """解析候选链：LLM_PROVIDERS JSON 数组（有序）；未配置/解析失败回退
    现状单候选（GLM_* 直读）——零配置迁移，坏配置不致命。"""
    raw = (settings.LLM_PROVIDERS or "").strip()
    if raw:
        try:
            chain = [
                ProviderConfig(**item) for item in json.loads(raw)
            ]
            if chain:
                return chain
            logger.warning(
                "LLM_PROVIDERS 为空数组，回退单候选",
                extra={"event": "llm_providers_fallback"},
            )
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.warning(
                "LLM_PROVIDERS 解析失败(%s)，回退单候选", exc,
                extra={"event": "llm_providers_fallback"},
            )
    return [
        ProviderConfig(
            name="primary",
            base_url=settings.GLM_BASE_URL,
            api_key=settings.GLM_API_KEY,
            model=settings.GLM_MODEL_ID,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )
    ]


# ==================== 共享熔断注册表（T3，design: 存储设计/一致性策略） ====================

import time  # noqa: E402

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"

_REDIS_ERRORS = (ConnectionError, TimeoutError, OSError)


def _state_key(name: str) -> str:
    return f"llm:fo:state:{name}"


def _fail_key(name: str) -> str:
    return f"llm:fo:fail:{name}"


def _probe_key(name: str) -> str:
    return f"llm:fo:probe:{name}"


class ProviderRegistry:
    """候选注册表：Redis 三键共享态（多实例一致视图）+ 不可达降级进程内镜像。

    - 无集中"当前主"指针：healthy_chain/current 由"健康候选按配置序取首"推导；
    - report_failure 仅 SWITCHABLE 计数（INCR 连续语义，成功 DEL 重置）；
    - 全部键带 TTL（状态键=冷却x2 自愈，防孤儿永久熔断）；
    - 观察模式（enabled=False）：仅记 would_failover，不动任何状态。
    """

    def __init__(self, chain, redis, threshold=3, cooldown=300, enabled=True,
                 builder=None):
        self._chain = list(chain)
        self._names = [c.name for c in self._chain]
        self._redis = redis
        self.threshold = threshold
        self.cooldown = cooldown
        self.enabled = enabled
        self._builder = builder
        self._models: dict[str, object] = {}
        # 降级镜像：Redis 不可达时的进程内兜底（每实例独立，短暂不一致可接受）
        self._local_fail: dict[str, int] = {}
        self._local_opened_at: dict[str, float] = {}

    # ---------- 实例供给 ----------

    def get_model(self, name: str):
        """按候选名取模型实例（惰性构造，构造即挂 TokenMeter）。"""
        if name not in self._models:
            cfg = next(c for c in self._chain if c.name == name)
            if self._builder is not None:
                self._models[name] = self._builder(cfg)
            else:
                from model.provider import build_candidate_model

                self._models[name] = build_candidate_model(cfg)
        return self._models[name]

    def inject_model(self, name: str, instance) -> None:
        """测试注入候选实例。"""
        self._models[name] = instance

    @property
    def first_name(self) -> str:
        """配置序首位候选名（代理属性解析阶段的当前主锚点）。"""
        return self._names[0]

    # ---------- 内部：状态推导 ----------

    def _derive(self, state, opened_at, now: float) -> str:
        if state != OPEN or opened_at is None:
            return CLOSED
        return HALF_OPEN if now - opened_at >= self.cooldown else OPEN

    def _log_degraded(self) -> None:
        logger.warning(
            "Redis 不可达，LLM 熔断状态降级进程内镜像",
            extra={"event": "llm_fo_redis_degraded"},
        )

    async def _state_of(self, name: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        try:
            data = await self._redis.hgetall(_state_key(name))
        except _REDIS_ERRORS:
            self._log_degraded()
            opened = self._local_opened_at.get(name)
            if opened is None:
                return CLOSED
            return self._derive(OPEN, opened, now)
        if not data:
            return CLOSED
        state = data.get("state")
        opened_at = data.get("opened_at")
        try:
            opened_at = float(opened_at) if opened_at is not None else None
        except (TypeError, ValueError):
            opened_at = None
        return self._derive(state, opened_at, now)

    # ---------- 上报 ----------

    async def report_failure(self, name: str, kind: str) -> None:
        if kind != "switchable":
            return  # RETRYABLE/FATAL 不计数（spec 熔断语义）
        if not self.enabled:
            logger.info(
                "would failover: %s 可切换故障（观察模式，未切换）", name,
                extra={"event": "would_failover", "provider": name},
            )
            return
        ttl = self.cooldown * 2
        try:
            count = await self._redis.incr(_fail_key(name))
            if count == 1:
                await self._redis.expire(_fail_key(name), ttl)
            if count >= self.threshold:
                await self._redis.hset(
                    _state_key(name),
                    mapping={"state": OPEN, "opened_at": str(time.time())},
                )
                await self._redis.expire(_state_key(name), ttl)
                logger.warning(
                    "LLM 候选 %s 熔断打开（连续可切换故障 %d）", name, count,
                    extra={"event": "llm_circuit_open", "provider": name,
                           "failures": count},
                )
        except _REDIS_ERRORS:
            self._log_degraded()
            self._local_fail[name] = self._local_fail.get(name, 0) + 1
            if self._local_fail[name] >= self.threshold:
                self._local_opened_at[name] = time.time()
                logger.warning(
                    "LLM 候选 %s 熔断打开（降级镜像计数）", name,
                    extra={"event": "llm_circuit_open", "provider": name,
                           "degraded": True},
                )

    async def report_success(self, name: str) -> None:
        self._local_fail.pop(name, None)
        try:
            await self._redis.delete(_fail_key(name))
        except _REDIS_ERRORS:
            self._log_degraded()

    async def mark_closed(self, name: str) -> None:
        """半开探测成功回写：回 closed（配置优先序回切依据）。"""
        self._local_opened_at.pop(name, None)
        self._local_fail.pop(name, None)
        try:
            await self._redis.delete(_state_key(name), _fail_key(name))
            logger.info(
                "LLM 候选 %s 熔断关闭（探测成功恢复）", name,
                extra={"event": "llm_circuit_close", "provider": name},
            )
        except _REDIS_ERRORS:
            self._log_degraded()

    async def mark_unhealthy(self, name: str) -> None:
        """探活失败剔除：复用熔断打开态（不进链；冷却期满仍可探测恢复）。"""
        ttl = self.cooldown * 2
        self._local_opened_at[name] = time.time()
        try:
            await self._redis.hset(
                _state_key(name),
                mapping={"state": OPEN, "opened_at": str(time.time())},
            )
            await self._redis.expire(_state_key(name), ttl)
            logger.warning(
                "LLM 候选 %s 探活失败，剔除出服务链", name,
                extra={"event": "llm_provider_unhealthy", "provider": name},
            )
        except _REDIS_ERRORS:
            self._log_degraded()

    # ---------- 链推导 ----------

    async def healthy_chain_names(self):
        """可承接请求的候选名（closed 按配置序）；全 open 兜底取首位。"""
        now = time.time()
        healthy = []
        for name in self._names:
            if await self._state_of(name, now=now) == CLOSED:
                healthy.append(name)
        if not healthy:
            healthy = [self._names[0]]  # 末级兜底：全故障仍尝试首位
        for name in healthy:
            yield name

    async def current_name(self) -> str:
        async for name in self.healthy_chain_names():
            return name
        return self._names[0]  # pragma: no cover

    # ---------- 探测锁（跨实例单飞） ----------

    async def acquire_probe_lock(self, name: str, ttl: int = 60) -> bool:
        try:
            got = await self._redis.set(_probe_key(name), "1", ex=ttl, nx=True)
            return bool(got)
        except _REDIS_ERRORS:
            self._log_degraded()
            return True  # Redis 故障时不阻塞探测（降级放行）

    # ---------- 快照 ----------

    async def snapshot(self) -> list[dict]:
        now = time.time()
        result = []
        for cfg in self._chain:
            name = cfg.name
            state = await self._state_of(name, now=now)
            try:
                raw_fail = await self._redis.get(_fail_key(name))
                failures = int(raw_fail) if raw_fail else 0
            except _REDIS_ERRORS:
                self._log_degraded()
                failures = self._local_fail.get(name, 0)
            result.append({
                "name": name,
                "state": state,
                "consecutive_failures": failures,
                "model": cfg.model,  # 无 api_key（CR 密钥红线）
            })
        return result


_registry: ProviderRegistry | None = None


def get_registry() -> ProviderRegistry:
    """进程单例（lifespan/代理层共用；测试直接构造实例并 reset）。"""
    global _registry
    if _registry is None:
        from config.settings import get_settings
        from data.redis_client import get_redis

        settings = get_settings()
        _registry = ProviderRegistry(
            chain=parse_providers(settings),
            redis=get_redis(),
            threshold=settings.LLM_CIRCUIT_FAIL_THRESHOLD,
            cooldown=settings.LLM_CIRCUIT_COOLDOWN,
            enabled=settings.LLM_FAILOVER_ENABLED,
        )
    return _registry


def reset_registry() -> None:
    global _registry
    _registry = None

