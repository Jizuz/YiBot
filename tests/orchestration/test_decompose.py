"""multi-intent-orchestration（任务2红）：意图拆解 schema 与封装。

契约（design §接口契约）：
- IntentItem：kind 白名单（含 other=域外，仲裁层剔除）+ 原文片段 + priority 1..9；
- MultiIntentDecision：intents（min 1）+ emergency 标记 + reason；
- decompose() 拆解封装：Mock 模型正常返回契约；失败/超时/解析异常
  → 退化单意图（整句 + 兜底 kind 判定，行为等价改造前单选）；
- SupervisorDecision 保留不动（回退路径）。
"""

import asyncio
from unittest import mock

import pytest

from orchestration.struct.schemas import IntentItem, MultiIntentDecision
from orchestration.supervisor import decompose_intents


def _valid_decision():
    return MultiIntentDecision(
        intents=[
            IntentItem(kind="symptom", text="我头疼", priority=2),
            IntentItem(kind="rights", text="约洁牙", priority=3),
        ],
        emergency=False,
        reason="拆解为症状与预约两个意图")


# ---------------- schema 契约 ----------------

def test_intent_item_whitelist_includes_other():
    kinds = {"symptom", "education", "rights", "triage", "chat", "weather", "other"}
    assert set(IntentItem.model_fields["kind"].annotation.__args__) == kinds


def test_multi_intent_decision_requires_at_least_one_intent():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        MultiIntentDecision(intents=[], reason="空")


def test_priority_range_validated():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        IntentItem(kind="symptom", text="t", priority=0)
    with pytest.raises(ValidationError):
        IntentItem(kind="symptom", text="t", priority=10)


# ---------------- 拆解封装：正向 ----------------

def test_decompose_returns_intent_dicts_and_emergency():
    captured = {}

    async def fake_model(messages):
        captured["messages"] = messages
        return _valid_decision()

    result = asyncio.run(decompose_intents("我头疼，约洁牙", model=fake_model))
    assert result["intents"] == [
        {"kind": "symptom", "text": "我头疼", "priority": 2},
        {"kind": "rights", "text": "约洁牙", "priority": 3},
    ]
    assert result["emergency"] is False


def test_decompose_passes_user_text_to_model():
    captured = {}

    async def fake_model(messages):
        captured["text"] = messages[-1].content
        return MultiIntentDecision(
            intents=[IntentItem(kind="chat", text="x", priority=5)],
            reason="r")

    asyncio.run(decompose_intents("用户原话", model=fake_model))
    assert "用户原话" in captured["text"]


# ---------------- 拆解封装：降级（失败/超时/解析异常）----------------

def _fallback_asserts(result, text):
    assert len(result["intents"]) == 1, "降级为单意图"
    assert result["intents"][0]["text"] == text, "保留整句原文"
    assert result["emergency"] is False
    assert result.get("degraded") is True, "标记降级供观测"


def test_decompose_model_exception_falls_back_single_intent():
    async def fake_model(messages):
        raise RuntimeError("模型超时")

    result = asyncio.run(decompose_intents("我头疼", model=fake_model))
    _fallback_asserts(result, "我头疼")
    assert result["intents"][0]["kind"] == "symptom", "含症状词时兜底 kind=symptom"


def test_decompose_invalid_schema_falls_back():
    async def fake_model(messages):
        return object()  # 非 MultiIntentDecision（解析异常等价）

    result = asyncio.run(decompose_intents("帮我查天气", model=fake_model))
    _fallback_asserts(result, "帮我查天气")
    assert result["intents"][0]["kind"] == "weather", "含天气词时兜底 kind=weather"


def test_decompose_fallback_unknown_text_defaults_chat():
    async def fake_model(messages):
        raise ValueError("parse error")

    result = asyncio.run(decompose_intents("随便说点什么", model=fake_model))
    _fallback_asserts(result, "随便说点什么")
    assert result["intents"][0]["kind"] == "chat", "无特征词兜底 kind=chat"


def test_decompose_empty_result_falls_back():
    async def fake_model(messages):
        return MultiIntentDecision(
            intents=[IntentItem(kind="chat", text="x", priority=5)], reason="r")

    result = asyncio.run(decompose_intents("你好", model=fake_model))
    assert result["degraded"] is False, "正常返回不降级"


# ---------------- SupervisorDecision 保留（回退路径不动）----------------

def test_supervisor_decision_schema_untouched():
    from orchestration.struct.schemas import SupervisorDecision

    d = SupervisorDecision(route="symptom_agent", reason="r")
    assert d.route == "symptom_agent"
