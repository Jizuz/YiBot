"""T3：rights 等价切换测试（spec: agent-private-memory / design: rights 等价重构细则）。

四件套替换后 `_rights_emit` 产物结构与既有行为完全一致（双写+goto/extra 原样
+业务字段完整）；意图/生成输入构造不变。
"""

from langchain_core.messages import AIMessage, HumanMessage

from orchestration.sub_agent import rights_agent
from orchestration.struct.consult_state import ConsultState


def _mem():
    return {
        "summary": "此前权益记录",
        "messages": [HumanMessage(content="查权益", id="h1")],
        "answered": False,
        "appointing": None,
    }


def test_rights_init_uses_generic_four_piece():
    """_init_mem 语义等价：缺槽初始化含业务默认键；存在则补缺。"""
    mem = rights_agent._init_mem({"messages": []})
    assert mem == {
        "summary": None, "messages": [],
        "answered": False, "appointing": None,
    }
    mem2 = rights_agent._init_mem({"messages": [], "rights_memory": {"summary": "s"}})
    assert mem2["summary"] == "s"
    assert mem2["answered"] is False and mem2["appointing"] is None


def test_rights_sync_mirror_idempotent():
    state = {"messages": [
        HumanMessage(content="q1", id="h1"),
        AIMessage(content="a1", id="a1"),
        HumanMessage(content="q2", id="h2"),
    ]}
    mem = _mem()
    rights_agent._sync_mirror(mem, state)
    rights_agent._sync_mirror(mem, state)
    assert [m.id for m in mem["messages"]] == ["h1", "h2"]


def test_rights_sync_covers_separated_user_messages():
    """S3 修正断言：被其他 Agent 回复分隔的用户消息不再漏同步（缺陷修复范围）。"""
    state = {"messages": [
        HumanMessage(content="我想预约洁牙", id="h1"),
        AIMessage(content="【education】科普回复", id="a_edu"),
        HumanMessage(content="就这周六吧", id="h2"),
    ]}
    mem = _mem()
    rights_agent._sync_mirror(mem, state)
    ids = [m.id for m in mem["messages"]]
    assert "h1" in ids and "h2" in ids
    assert all(m.id != "a_edu" for m in mem["messages"])


def test_rights_emit_structure_unchanged():
    """统一出口产物结构：双写 + goto/extra 原样 + 业务字段完整保留。"""
    mem = _mem()
    ai = AIMessage(content="您的权益如下", id="a9")
    cmd = rights_agent._rights_emit(
        mem, ai, "supervisor", extra={"active_agent": None, "appointing_done": True}
    )
    assert cmd.goto == "supervisor"
    update = cmd.update
    assert update["messages"] == [ai]
    assert update["rights_memory"] is mem
    assert mem["messages"][-1] is ai            # 镜像追加
    assert mem["answered"] is False             # 业务字段完整
    assert mem["appointing"] is None
    assert update["active_agent"] is None       # extra 原样
    assert update["appointing_done"] is True


def test_rights_slot_name_constant():
    """槽位名与既有持久化键一致（跨会话兼容）。"""
    import inspect
    source = inspect.getsource(rights_agent)
    assert '"rights_memory"' in source
