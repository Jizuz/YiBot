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
