"""编排层模型供给（T19 消除单例；llm-failover T4 增强为容灾代理）。

- get_orch_model()：懒代理，属性访问时解析当前实例——生产经共享熔断注册表
  （Redis 多实例一致）获得**链式容灾**：SWITCHABLE 故障当次换下一健康候选重试、
  RETRYABLE/FATAL_BIZ 原样穿透；set_model 注入的 mock **直通不受容灾影响**
  （测试语义与现状一致，特征测试锁定）；
- 同步 callable 原样转发（全项目调用点均 ainvoke，异步路径才具备链式重试条件）；
- 各 Agent 文件统一 `model = get_orch_model()`，node 函数体零改动。
"""

import inspect
import logging

from core.llm_errors import RETRYABLE, SWITCHABLE, classify
from model.provider import chat_model

logger = logging.getLogger("yibot.model.proxy")

_instances: dict[str, object] = {}
_injected: set[str] = set()


def get_model(name: str = "default"):
    if name not in _instances:
        _instances[name] = chat_model()
    return _instances[name]


def set_model(instance, name: str = "default") -> None:
    """注入模型实例（单测 mock 用）：注入实例直通，不参与 failover。"""
    _instances[name] = instance
    _injected.add(name)


def reset_models() -> None:
    _instances.clear()
    _injected.clear()


class _LazyModelProxy:
    """属性级懒代理：注入实例直通；registry 模式下 async callable 链式容灾。

    链收集发生在 async 调用体内（事件循环内安全），属性解析阶段不做任何
    阻塞式异步操作。
    """

    def __init__(self, name: str = "default", registry=None):
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_registry", registry)

    def _resolve_registry(self):
        registry = object.__getattribute__(self, "_registry")
        if registry is not None:
            return registry
        from model.failover import get_registry

        registry = get_registry()
        object.__setattr__(self, "_registry", registry)
        return registry

    def __getattr__(self, attr: str):
        name = object.__getattribute__(self, "_name")
        # 注入实例直通（现状语义：测试 mock 不受容灾影响）
        if name in _injected:
            return getattr(get_model(name), attr)

        registry = self._resolve_registry()

        # 结构化调用特判：返回链式降级 Runnable（with_fallbacks API 坑的封装）
        if attr == "with_structured_output":
            def _structured(schema):
                from model.fallback_wrapper import StructuredFallbackRunnable

                return StructuredFallbackRunnable(schema, registry)

            return _structured

        # 属性解析以配置序首位为当前主（链的实际选择延后到 async 调用体内）
        primary = registry.get_model(registry.first_name)
        target = getattr(primary, attr)

        if not callable(target) or not inspect.iscoroutinefunction(target):
            return target  # 非 async callable / 属性：原样转发

        method_name = attr

        async def _failover_call(*args, **kwargs):
            chain = [n async for n in registry.healthy_chain_names()]
            last_exc = None
            for candidate_name in chain:
                model = registry.get_model(candidate_name)
                try:
                    result = await getattr(model, method_name)(*args, **kwargs)
                    await registry.report_success(candidate_name)
                    return result
                except Exception as exc:  # noqa: BLE001 - 分类处置收敛于此
                    kind = classify(exc)
                    if kind == SWITCHABLE:
                        await registry.report_failure(candidate_name, kind)
                        logger.warning(
                            "LLM 候选 %s 可切换故障，降级下一候选（%s）",
                            candidate_name, exc,
                            extra={"event": "llm_failover",
                                   "provider": candidate_name, "kind": kind},
                        )
                        if not registry.enabled:
                            raise  # 观察模式：行为与现状一致，原样上抛
                        last_exc = exc
                        continue
                    # RETRYABLE / FATAL_BIZ：穿透（换模型无意义/原生重试已耗尽）
                    raise
            raise last_exc

        return _failover_call


def get_orch_model(name: str = "default") -> _LazyModelProxy:
    return _LazyModelProxy(name)
