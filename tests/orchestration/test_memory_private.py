"""T1：私有记忆四件套通用化测试（spec: agent-private-memory / design: 接口契约）。

覆盖：init 幂等容错 / sync 按 id 幂等且仅取尾部 Human 段 / fold 保尾8+摘要合并
+失败降级丢头 / append_to_mirror / private_messages 构造 / 三份领域折叠模板。
"""

import asyncio
import logging

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from orchestration.struct import memory as mem_mod
from orchestration.struct.memory import (
    EDUCATION_FOLD_PROMPT,
    SYMPTOM_FOLD_PROMPT,
    TRIAGE_FOLD_PROMPT,
    append_to_mirror,
    fold_private_mirror,
    init_private_memory,
    private_messages,
    sync_private_mirror,
)


class FakeFoldModel:
    """fold_messages 用：可编程成功/失败。"""

    def __init__(self, content="合并后的领域摘要", fail=False):
        self.content = content
        self.fail = fail
        self.calls = []

    async def ainvoke(self, msgs):
        self.calls.append(msgs)
        if self.fail:
            raise RuntimeError("fold llm down")
        from langchain_core.messages import AIMessage

        return AIMessage(content=self.content)


def _msg(role: str, content: str, msg_id: str | None = None):
    cls = HumanMessage if role == "h" else AIMessage
    return cls(content=content, id=msg_id)


# ---------------- init_private_memory ----------------

def test_init_creates_defaults_when_slot_missing():
    state = {}
    mem = init_private_memory(state, "symptom_memory")
    assert mem == {"summary": None, "messages": []}


def test_init_is_idempotent_and_fills_missing_keys():
    state = {"symptom_memory": {"summary": "既有摘要"}}
    mem = init_private_memory(state, "symptom_memory")
    assert mem["summary"] == "既有摘要"
    assert mem["messages"] == []


def test_init_tolerates_corrupted_slot():
    state = {"symptom_memory": "不是dict"}
    mem = init_private_memory(state, "symptom_memory")
    assert mem == {"summary": None, "messages": []}


def test_init_supports_extra_defaults():
    state = {}
    mem = init_private_memory(
        state, "rights_memory",
        defaults={"answered": False, "appointing": None},
    )
    assert mem == {
        "summary": None, "messages": [],
        "answered": False, "appointing": None,
    }


# ---------------- sync_private_mirror ----------------

def test_sync_picks_tail_human_run_after_last_ai():
    state = {"messages": [
        _msg("h", "问1", "h1"),
        _msg("a", "答1", "a1"),
        _msg("h", "问2", "h2"),
        _msg("h", "问3", "h3"),
    ]}
    mem = {"summary": None, "messages": []}
    sync_private_mirror(mem, state)
    # 全量用户消息语义（S3 修正）：含被 AI 回复分隔的问1
    assert [m.id for m in mem["messages"]] == ["h1", "h2", "h3"]
    # 他 Agent 回复不入镜
    assert all(isinstance(m, HumanMessage) for m in mem["messages"])


def test_sync_is_idempotent_by_message_id():
    state = {"messages": [_msg("h", "问1", "h1")]}
    mem = {"summary": None, "messages": []}
    sync_private_mirror(mem, state)
    sync_private_mirror(mem, state)  # 重复同步不重复入镜
    assert len(mem["messages"]) == 1


def test_sync_appends_to_existing_mirror():
    state = {"messages": [_msg("h", "新问题", "h9")]}
    mem = {"summary": None, "messages": [_msg("a", "旧答", "a1")]}
    sync_private_mirror(mem, state)
    assert [m.id for m in mem["messages"]] == ["a1", "h9"]


# ---------------- fold_private_mirror ----------------

def test_fold_noop_at_limit():
    mem = {"summary": None, "messages": [_msg("h", f"m{i}", f"h{i}") for i in range(12)]}
    before = list(mem["messages"])
    asyncio.run(fold_private_mirror(mem, FakeFoldModel(), SYMPTOM_FOLD_PROMPT, "symptom"))
    assert mem["messages"] == before
    assert mem["summary"] is None


def test_fold_keeps_tail_and_merges_summary():
    msgs = [_msg("h" if i % 2 == 0 else "a", f"m{i}", f"m{i}") for i in range(13)]
    mem = {"summary": "旧摘要", "messages": msgs}
    model = FakeFoldModel(content="新领域摘要")
    asyncio.run(fold_private_mirror(mem, model, SYMPTOM_FOLD_PROMPT, "symptom"))
    assert mem["summary"] == "新领域摘要"
    assert len(mem["messages"]) == mem_mod.PRIVATE_KEEP_TAIL
    assert mem["messages"] == msgs[-mem_mod.PRIVATE_KEEP_TAIL:]
    assert model.calls, "折叠必须实际调用 LLM"


def test_fold_degrades_on_llm_failure(caplog):
    msgs = [_msg("h" if i % 2 == 0 else "a", f"m{i}", f"m{i}") for i in range(13)]
    mem = {"summary": "旧摘要保留", "messages": msgs}
    with caplog.at_level(logging.WARNING, logger="yibot.memory.symptom"):
        asyncio.run(
            fold_private_mirror(mem, FakeFoldModel(fail=True), SYMPTOM_FOLD_PROMPT, "symptom")
        )
    assert mem["summary"] == "旧摘要保留"          # 摘要不被破坏
    assert len(mem["messages"]) == mem_mod.PRIVATE_KEEP_TAIL  # 丢弃头部保尾部
    assert any(
        getattr(r, "event", "") == "private_fold" for r in caplog.records
    ), "降级必须记录 private_fold 日志"


# ---------------- append_to_mirror / private_messages ----------------

def test_append_to_mirror():
    mem = {"summary": None, "messages": []}
    ai = AIMessage(content="回复", id="a1")
    result = append_to_mirror(mem, ai)
    assert result is mem and mem["messages"] == [ai]


def test_private_messages_with_summary():
    mem = {
        "summary": "此前采集：头疼三天",
        "messages": [_msg("h", "问1", "h1")],
    }
    msgs = private_messages(mem, "主PROMPT", "此前症状采集记录摘要")
    assert isinstance(msgs[0], SystemMessage)
    assert "主PROMPT" in msgs[0].content
    assert "此前症状采集记录摘要" in msgs[0].content
    assert "头疼三天" in msgs[0].content
    assert msgs[1:] == mem["messages"]


def test_private_messages_without_summary_has_no_background():
    mem = {"summary": None, "messages": []}
    msgs = private_messages(mem, "P", "标题")
    assert msgs == [SystemMessage(content="P")]


# ---------------- 领域折叠模板 ----------------

@pytest.mark.parametrize(
    ("prompt", "keyword"),
    [
        (SYMPTOM_FOLD_PROMPT, "症状"),
        (EDUCATION_FOLD_PROMPT, "科普"),
        (TRIAGE_FOLD_PROMPT, "分诊"),
    ],
)
def test_domain_fold_prompts_carry_focus(prompt: str, keyword: str):
    assert keyword in prompt
    assert "{existing}" in prompt and "{conversation}" in prompt
