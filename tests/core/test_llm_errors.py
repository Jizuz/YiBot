"""T1：LLM 故障分类器测试（spec: llm-failover / design: 接口契约）。

分类矩阵：openai 原生异常 × langchain 包装层 × status_code 兜底 × 业务错误 ×
未知异常（恒 RETRYABLE，保守不切换——CR 红线）。
"""

from unittest import mock

import openai
import pytest

from core.llm_errors import FATAL_BIZ, RETRYABLE, SWITCHABLE, classify


def _status_error(cls, code: int, message: str = "boom"):
    """构造 openai APIStatusError 子类实例（response 以 mock 注入）。"""
    response = mock.Mock()
    response.status_code = code
    response.headers = {}
    response.text = message
    return cls(message, response=response, body=None)


# ---------------- SWITCHABLE：不可重试、可切换 ----------------

@pytest.mark.parametrize(
    ("cls", "code"),
    [
        (openai.NotFoundError, 404),
        (openai.AuthenticationError, 401),
        (openai.PermissionDeniedError, 403),
        (openai.APIStatusError, 404),
        (openai.APIStatusError, 401),
        (openai.APIStatusError, 403),
    ],
)
def test_switchable_status(cls, code):
    assert classify(_status_error(cls, code)) == SWITCHABLE


# ---------------- RETRYABLE：瞬时，交原生重试 ----------------

@pytest.mark.parametrize(
    ("cls", "code"),
    [
        (openai.RateLimitError, 429),        # 429 恒 RETRYABLE（CR 红线）
        (openai.InternalServerError, 500),
        (openai.APIStatusError, 502),
        (openai.APIStatusError, 503),
    ],
)
def test_retryable_status(cls, code):
    assert classify(_status_error(cls, code)) == RETRYABLE


def test_timeout_and_connection_retryable():
    assert classify(openai.APITimeoutError(request=mock.Mock())) == RETRYABLE
    assert classify(openai.APIConnectionError(request=mock.Mock())) == RETRYABLE


# ---------------- FATAL_BIZ：业务错误，穿透 ----------------

@pytest.mark.parametrize(
    "message",
    [
        "This model's maximum context length is 4096 tokens",
        "context_length_exceeded",
        "Request was rejected due to content safety policy",
        "content filter triggered",
    ],
)
def test_fatal_biz_context_and_safety(message):
    assert classify(_status_error(openai.BadRequestError, 400, message)) == FATAL_BIZ


# ---------------- langchain 包装层（跟随 cause） ----------------

def test_langchain_wrapped_exception_follows_cause():
    """langchain_openai 再包装的异常按底层 openai 异常分类（e2e 实证场景）。"""
    inner = _status_error(openai.NotFoundError, 404, "Model not exist.")
    wrapped = RuntimeError("langchain wrapper")
    wrapped.__cause__ = inner
    assert classify(wrapped) == SWITCHABLE


def test_langchain_wrapped_rate_limit_follows_cause():
    inner = _status_error(openai.RateLimitError, 429)
    wrapped = ValueError("wrapper")
    wrapped.__cause__ = inner
    assert classify(wrapped) == RETRYABLE


# ---------------- 未知异常：恒 RETRYABLE（保守不切换） ----------------

@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("任意未知错误"),
        ValueError("x"),
        TimeoutError("t"),
        KeyError("k"),
        Exception("plain"),
    ],
)
def test_unknown_always_retryable(exc):
    assert classify(exc) == RETRYABLE


# ---------------- 常量取值（对外契约） ----------------

def test_constants():
    assert RETRYABLE == "retryable"
    assert SWITCHABLE == "switchable"
    assert FATAL_BIZ == "fatal_biz"
