"""结构化调用降级 Runnable（llm-failover T5，design: 选型#3）。

LangChain `with_fallbacks` 包装后无 with_structured_output 方法（API 坑）——
本 Runnable 在 ainvoke 内对健康候选链逐个**惰性**做
`candidate.with_structured_output(schema)` 尝试：
  结构化成功 → 返回；结构化失败 → 同候选纯文本重试一次（JSON 解析为 schema）；
  文本也败（SWITCHABLE）→ 计数并换下一候选；链尽上抛末级异常。
RETRYABLE / FATAL_BIZ 原样穿透（与代理包装口径一致）。
"""

import logging

from core.llm_errors import SWITCHABLE, classify

logger = logging.getLogger("yibot.model.fallback_wrapper")


class StructuredFallbackRunnable:
    """结构化输出版链式降级（schema 在调用时可见——惰性包装）。"""

    def __init__(self, schema, registry):
        self._schema = schema
        self._registry = registry

    async def ainvoke(self, msgs, *args, **kwargs):
        registry = self._registry
        schema = self._schema
        chain = [name async for name in registry.healthy_chain_names()]
        last_exc = None
        for name in chain:
            model = registry.get_model(name)
            # ① 结构化通道
            try:
                structured = model.with_structured_output(schema)
                result = await structured.ainvoke(msgs, *args, **kwargs)
                await registry.report_success(name)
                return result
            except Exception as exc:  # noqa: BLE001 - 分类处置收敛于此
                kind = classify(exc)
                if kind != SWITCHABLE:
                    raise  # RETRYABLE/FATAL 穿透
                await registry.report_failure(name, kind)

            # ② 同候选纯文本重试一次
            try:
                text_result = await model.ainvoke(msgs, *args, **kwargs)
                parsed = schema.model_validate_json(text_result.content)
                await registry.report_success(name)
                logger.info(
                    "结构化降级：候选 %s 文本通道解析成功", name,
                    extra={"event": "llm_failover", "provider": name,
                           "channel": "text_retry"},
                )
                return parsed
            except Exception as exc:  # noqa: BLE001
                kind = classify(exc)
                if kind == SWITCHABLE:
                    await registry.report_failure(name, kind)
                    if not registry.enabled:
                        raise  # 观察模式：现状行为
                    last_exc = exc
                    continue
                raise
        raise last_exc
