"""multi-intent-orchestration（任务1红）：arbitrate 仲裁纯函数。

契约（design §接口契约 / spec 分支场景）：
- 入参：本轮新拆解意图 [{kind, text, priority}] + 图状态（含旧队列 intent_queue）+ emergency 标记；
- 五规则：白名单过滤（防注入）→ 急症清队（整体丢弃，不留残队，triage 置顶）
  → 流程锁定（appointing 中 rights 置顶）→ priority 升序 → 同 kind 合并；
- 超 5 截断 + 告警；空输入/全剔除 → 空队（收尾语义由调用方消费）；
- 纯函数：无 IO / 无全局状态。
"""

from orchestration.supervisor import arbitrate

WHITE = {"symptom", "education", "rights", "triage", "chat", "weather"}


def intent(kind, text="t", priority=5):
    return {"kind": kind, "text": text, "priority": priority}


def kinds(queue):
    return [i["kind"] for i in queue]


# ---------------- 规则①：白名单过滤 ----------------

def test_empty_input_returns_empty_queue():
    assert arbitrate([], {}) == []


def test_non_whitelist_kinds_filtered():
    queue = arbitrate(
        [intent("hack_admin"), intent("other"), intent("symptom")], {})
    assert kinds(queue) == ["symptom"]


def test_all_filtered_returns_empty():
    assert arbitrate([intent("hack_admin"), intent("unknown")], {}) == []


# ---------------- 规则②：急症清队（整体丢弃，不留残队）----------------

def test_emergency_drops_old_queue_and_non_triage():
    state = {"intent_queue": [intent("weather"), intent("rights")]}
    queue = arbitrate(
        [intent("symptom"), intent("triage", "胸痛", 3)], state, emergency=True)
    assert kinds(queue) == ["triage"], "急症时仅 triage 置顶，其余（新+旧）全丢弃"
    assert queue[0]["priority"] == 1, "急症项 priority 强制 1"


def test_emergency_without_triage_intent_synthesizes_one():
    state = {"intent_queue": [intent("weather")]}
    queue = arbitrate([intent("symptom")], state, emergency=True)
    assert kinds(queue) == ["triage"], "无 triage 意图时合成急症项"


def test_emergency_flag_false_keeps_normal_merge():
    state = {"intent_queue": [intent("weather")]}
    queue = arbitrate([intent("symptom")], state, emergency=False)
    assert kinds(queue) == ["symptom", "weather"], "非急症旧队列保留合并"


# ---------------- 规则③：流程锁定（appointing 中 rights 置顶）----------------

def test_appointing_locks_rights_at_head():
    state = {"rights_memory": {"appointing": True},
             "intent_queue": [intent("weather")]}
    queue = arbitrate([intent("symptom", priority=1), intent("rights", "约洁牙", 9)], state)
    assert kinds(queue)[0] == "rights", "appointing 中 rights 锁定队首（priority 最低也不动摇）"
    assert set(kinds(queue)) == {"rights", "symptom", "weather"}


def test_appointing_without_rights_keeps_priority_order():
    state = {"rights_memory": {"appointing": True}}
    queue = arbitrate([intent("symptom", priority=4), intent("weather", priority=2)], state)
    assert kinds(queue) == ["weather", "symptom"]


# ---------------- 规则④：priority 升序 ----------------

def test_priority_ascending_sort():
    queue = arbitrate(
        [intent("weather", priority=7), intent("symptom", priority=2), intent("chat", priority=5)], {})
    assert kinds(queue) == ["symptom", "chat", "weather"]


def test_stable_order_within_same_priority():
    queue = arbitrate([intent("symptom", "a", 3), intent("weather", "b", 3)], {})
    assert kinds(queue) == ["symptom", "weather"], "同优先级保持输入顺序（稳定排序）"


# ---------------- 规则⑤：同 kind 合并 ----------------

def test_same_kind_merged_head_single_item():
    queue = arbitrate(
        [intent("symptom", "头疼", 2), intent("symptom", "乏力", 3),
         intent("weather", priority=6)], {})
    assert kinds(queue) == ["symptom", "weather"]
    assert "头疼" in queue[0]["text"] and "乏力" in queue[0]["text"], "同 kind 原文合并"


def test_merge_with_old_queue_same_kind():
    state = {"intent_queue": [intent("rights", "旧约洁牙", 4)]}
    queue = arbitrate([intent("rights", "新约洗牙", 4)], state)
    assert kinds(queue) == ["rights"], "新旧同 kind 合并为单项"
    assert "旧约洁牙" in queue[0]["text"] and "新约洗牙" in queue[0]["text"]


# ---------------- 旧队列合并语义 ----------------

def test_old_queue_remaining_preserved_after_new_input():
    state = {"intent_queue": [intent("rights", "约洁牙", 3), intent("weather", priority=6)]}
    queue = arbitrate([intent("symptom", "头疼", 2)], state)
    assert set(kinds(queue)) == {"symptom", "rights", "weather"}
    assert kinds(queue)[0] == "symptom", "按 priority 全局重排"


# ---------------- 边界：截断与空 state ----------------

def test_over_five_intents_truncated_with_priority():
    intents = [intent("weather", priority=9), intent("chat", priority=8), intent("education", priority=7),
               intent("rights", priority=6), intent("symptom", priority=5), intent("triage", priority=1)]
    queue = arbitrate(intents, {})
    assert len(queue) == 5
    assert kinds(queue) == ["triage", "symptom", "rights", "education", "chat"], "截掉优先级最低项"


def test_state_without_queue_field_treated_as_empty():
    queue = arbitrate([intent("symptom")], {})
    assert kinds(queue) == ["symptom"]


def test_pure_function_no_input_mutation():
    """纯函数：不得改写入参（新意图列表与 state 均原样）。"""
    new_intents = [intent("symptom", "a", 2), intent("weather", "b", 6)]
    old_queue = [intent("rights", "旧", 3)]
    state = {"intent_queue": old_queue}
    arbitrate(new_intents, state)
    assert new_intents == [intent("symptom", "a", 2), intent("weather", "b", 6)]
    assert state["intent_queue"] == [intent("rights", "旧", 3)]
