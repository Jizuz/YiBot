from langchain_core.messages import AIMessage, SystemMessage
from langgraph.types import Command

from orchestration.model_provider import get_orch_model as _get_model
from orchestration.struct.consult_state import ConsultState
from orchestration.struct.memory import (
    SYMPTOM_FOLD_PROMPT,
    append_to_mirror,
    fold_private_mirror,
    init_private_memory,
    private_messages,
    sync_private_mirror,
)
from orchestration.struct.schemas import CollectionStatus
from orchestration.prompts.symptom import SYMPTOM_PROMPT, COLLECTION_JUDGE_PROMPT

model = _get_model()

_SLOT = "symptom_memory"
_SUMMARY_TITLE = "此前症状采集记录摘要"


async def symptom_agent_node(state: ConsultState) -> Command:
    """症状采集子 Agent，支持多轮追问。（S3：私有记忆接入，消费私有视图）"""
    turn = state.get("agent_turn_count", 0)
    # 私有记忆四件套：init → sync → fold（入口折叠，超 12 条才触发）
    mem = sync_private_mirror(init_private_memory(state, _SLOT), state)
    await fold_private_mirror(mem, model, SYMPTOM_FOLD_PROMPT, "symptom")

    # 硬上限保护
    if turn >= 3:
        # 强制总结并返回 Supervisor（总结输入也是私有视图）
        summary = await model.ainvoke(
            private_messages(mem, "基于已有信息，生成一段简短的症状总结。", _SUMMARY_TITLE)
        )
        ai = AIMessage(content=f"症状采集完成：{summary.content}")
        append_to_mirror(mem, ai)
        return Command(
            goto="supervisor",
            update={
                "messages": [ai],
                "symptom_memory": mem,
                "active_agent": None,
                "agent_turn_count": 0,
                "pending_triage": True,
                "symptom_summary": summary.content,
            },
        )

    # 正常追问（私有视图：全部用户消息 + 自身历史回复 + 私有摘要背景，不含他 Agent 回复）
    resp = await model.ainvoke(
        private_messages(
            mem, SYMPTOM_PROMPT.format(collected="见对话历史"), _SUMMARY_TITLE
        )
    )

    try:
        # 判断是否还需要继续追问（判断器输入同私有视图 + 当前回复）
        need_more = await should_continue_collecting(state, mem, resp, turn)
    except Exception:
        # 降级：达到轮数上限就总结，否则问一个通用问题
        if turn >= 2:
            need_more = CollectionStatus(decision="summarize", reason="fallback")
        else:
            need_more = CollectionStatus(
                decision="continue",
                next_question="能再详细描述一下您的症状吗？",
                reason="fallback",
            )

    if need_more and getattr(need_more, "decision", "continue") == "continue":
        # 追问：把问题发给用户，等待下一轮输入
        append_to_mirror(mem, resp)
        return Command(
            goto="__end__",  # 结束本轮，等待用户输入后重新进入 graph
            update={
                "messages": [resp],
                "symptom_memory": mem,
                "agent_turn_count": turn + 1,
            },
        )
    else:
        # 采集完成，返回 Supervisor
        append_to_mirror(mem, resp)
        return Command(
            goto="supervisor",
            update={
                "messages": [resp],
                "symptom_memory": mem,
                "active_agent": None,
                "agent_turn_count": 0,
                "pending_triage": True,
                "symptom_summary": resp.content,
            },
        )


async def should_continue_collecting(
    state: ConsultState,
    mem: dict,
    agent_response,
    turn_count: int,
) -> CollectionStatus:
    """用 LLM 判断症状采集是否可以结束。（输入切私有视图：镜像 + 当前回复）"""
    context_messages = list(mem.get("messages") or [])
    if agent_response is not None:
        context_messages.append(agent_response)

    status = await model.with_structured_output(CollectionStatus).ainvoke([
        SystemMessage(content=COLLECTION_JUDGE_PROMPT),
        *context_messages,
        SystemMessage(content=f"当前已追问轮数：{turn_count}"),
    ])

    return status
