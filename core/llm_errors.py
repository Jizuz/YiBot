"""LLM 故障分类器（llm-failover T1，spec: llm-failover）。

- 三分类封闭表（CR 红线：本表外无散落判断）：
  RETRYABLE  瞬时（429/5xx/超时/连接）→ 交 ChatOpenAI 原生重试，不熔断
  SWITCHABLE 不可重试可切换（404 模型不存在/401 鉴权/403 余额）→ 计熔断+切换
  FATAL_BIZ  业务错误（上下文超限/内容安全）→ 原样穿透（换模型无意义）
- 双层映射：langchain 包装异常（含 __cause__）→ openai 原生类型 → status_code 兜底；
- **未知异常恒 RETRYABLE**（保守：宁可多一次原生重试，绝不误切换）。
"""

import openai

RETRYABLE = "retryable"
SWITCHABLE = "switchable"
FATAL_BIZ = "fatal_biz"

# 可切换：确定性状态码（模型下线/鉴权/额度）——熔断误切防线：仅此三类
_SWITCHABLE_CODES = {404, 401, 403}

# 业务错误特征（上下文超限 / 内容安全）
_FATAL_MARKERS = (
    "context length",
    "context_length_exceeded",
    "maximum context",
    "content safety",
    "content filter",
)

_RETRYABLE_TYPES = (
    openai.APITimeoutError,
    openai.APIConnectionError,
)


def _classify_one(exc: BaseException) -> str | None:
    """单层判定：openai 原生类型/status_code；非 openai 异常返回 None。"""
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()

    if any(marker in text for marker in _FATAL_MARKERS):
        return FATAL_BIZ
    if isinstance(exc, _RETRYABLE_TYPES):
        return RETRYABLE
    if isinstance(exc, openai.RateLimitError):
        return RETRYABLE  # 429 恒 RETRYABLE（CR 红线）
    if status is not None:
        if status in _SWITCHABLE_CODES:
            return SWITCHABLE
        if status >= 500 or status == 429:
            return RETRYABLE
        if status == 400:
            # 400 已过 _FATAL_MARKERS 判定 → 其余 400 视为请求构造问题（业务错误）
            return FATAL_BIZ
        return RETRYABLE
    if isinstance(exc, openai.OpenAIError):
        return RETRYABLE
    return None


def classify(exc: BaseException) -> str:
    """封闭三分类：沿 __cause__ 链逐层判定（langchain 包装跟随底层）；
    全链无命中（未知异常）恒 RETRYABLE（保守不切换）。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        result = _classify_one(current)
        if result is not None:
            return result
        current = current.__cause__
    return RETRYABLE
