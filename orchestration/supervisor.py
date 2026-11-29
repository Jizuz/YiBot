import logging
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage

from langgraph.graph import StateGraph, START, END, MessagesState
from langgraph.types import Command

from orchestration.struct.consult_state import ConsultState
from orchestration.struct.memory import WINDOW_ROUNDS, background_block, fold_messages, recent_rounds
from orchestration.struct.schemas import SupervisorDecision
from orchestration.sub_agent.education_agent import education_agent_node
from orchestration.sub_agent.rights_agent import rights_agent_node
from orchestration.sub_agent.symptom_agent import symptom_agent_node
from orchestration.sub_agent.triage_agent import triage_agent_node
from orchestration.sub_agent.tool_agent import tool_agent_node
from orchestration.model_provider import get_orch_model as _get_model
from tools.custom_tools import *
from orchestration.prompts.supervisor import SUPERVISOR_PROMPT
logger = logging.getLogger("orchestration.supervisor")

# ==================== 多意图队列仲裁（multi-intent-orchestration）====================

# 意图类型白名单：越界（含注入伪造）一律剔除不路由
INTENT_KIND_WHITELIST = {"symptom", "education", "rights", "triage", "chat", "weather"}
# 单轮合并后队列上限（超出截断并告警）
_MAX_INTENTS = 5

# kind → 执行域映射（multi-intent-orchestration：weather 等只读意图走 tool_agent）
KIND_TO_AGENT = {
    "symptom": "symptom_agent",
    "education": "education_agent",
    "rights": "rights_agent",
    "triage": "triage_agent",
    "weather": "tool_agent",
    "chat": "final_response",
}


def arbitrate(intents: list[dict], state: dict, emergency: bool = False) -> list[dict]:
    """多意图队首仲裁（纯函数：无 IO、不改写输入）。

    规则顺序（安全 > 流程完整性 > 语义优先级）：
    ① 白名单过滤：kind 越界剔除（防 prompt 注入伪造意图域）并告警；
    ② 急症清队：emergency 时旧队列与本轮非急症意图**整体丢弃**（不留残队），
       triage 意图置顶（无则合成急症项，priority=1）；
    ③ 同 kind 合并：text 拼接、priority 取最小、位置取首现序；
    ④ priority 升序稳定排序（新旧队列全局重排）；
    ⑤ 流程锁定：rights_memory.appointing 为真时 rights 项锁定队首（防预约流程漂移）；
    ⑥ 超过上限截断（保留优先级最高的前 N 项）并告警。

    返回整队替换语义的新队列（调用方全量写回 intent_queue）。
    """
    old_queue = list((state or {}).get("intent_queue") or [])

    # ② 急症清队（早返回：安全 > 流程完整性，原队列与新非急症意图全丢弃）
    if emergency:
        triage_items = [i for i in intents if i.get("kind") == "triage"]
        text = "；".join(str(i.get("text", "")) for i in triage_items) or "急症信号"
        return [{"kind": "triage", "text": text, "priority": 1}]

    # ① 白名单过滤（新意图与旧队列分别判定，剔除告警）
    def _keep(items):
        return [dict(i) for i in items if i.get("kind") in INTENT_KIND_WHITELIST]

    dropped = (len(intents) - len(_keep(intents))) + (len(old_queue) - len(_keep(old_queue)))
    if dropped:
        logger.warning(
            "arbitrate dropped %d non-whitelist intent(s)（防注入剔除）", dropped,
            extra={"event": "arbitrate_dropped", "dropped": dropped})

    merged = _keep(intents) + _keep(old_queue)

    # ③ 同 kind 合并（text 拼接、priority 取最小、保持首现序）
    by_kind: dict[str, dict] = {}
    order: list[str] = []
    for item in merged:
        kind = item["kind"]
        if kind not in by_kind:
            by_kind[kind] = {"kind": kind, "text": str(item.get("text", "")),
                             "priority": int(item.get("priority", 9))}
            order.append(kind)
        else:
            existing = by_kind[kind]
            existing["text"] = f"{existing['text']}；{item.get('text', '')}"
            existing["priority"] = min(existing["priority"], int(item.get("priority", 9)))
    queue = [by_kind[k] for k in order]

    # ④ priority 升序（Python sorted 稳定：同优先级保持合并序）
    queue.sort(key=lambda i: i["priority"])

    # ⑤ 流程锁定：预约进行中 rights 锁定队首（其余顺延，绝不插队）
    if (state or {}).get("rights_memory", {}).get("appointing"):
        rights_idx = next((i for i, item in enumerate(queue) if item["kind"] == "rights"), None)
        if rights_idx is not None:
            queue.insert(0, queue.pop(rights_idx))

    # ⑥ 超 5 截断（告警：用户重述成本已由截断提示承接）
    if len(queue) > _MAX_INTENTS:
        logger.warning(
            "arbitrate truncated to %d intents (total %d)", _MAX_INTENTS, len(queue),
            extra={"event": "arbitrate_truncated", "total": len(queue)})
        queue = queue[:_MAX_INTENTS]
    return queue


# 兜底关键词（拆解失败时的整句粗判）：命中即用，无命中默认 chat
_FALLBACK_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("symptom", ("疼", "痛", "咳", "烧", "发热", "腹泻", "头晕", "恶心", "呕吐", "乏力")),
    ("weather", ("天气", "气温", "下雨", "温度多少")),
    ("rights", ("权益", "预约", "约", "洁牙", "门店")),
    ("education", ("科普", "健康知识", "吃什么", "注意什么")),
]


def _fallback_kind(text: str) -> str:
    for kind, words in _FALLBACK_RULES:
        if any(w in text for w in words):
            return kind
    return "chat"


async def decompose_intents(text: str, model=None) -> dict:
    """把用户本轮输入拆解为多意图清单（multi-intent-orchestration 任务2）。

    - model：async callable(messages) -> MultiIntentDecision（测试注入桩；
      缺省用全局模型 with_structured_output 绑定）；
    - 降级：任何异常（超时/网络/解析）→ 退化为单意图（整句 + 关键词兜底 kind），
      degraded=True 供观测——行为等价改造前单选路由，不中断会话。
    """
    from orchestration.struct.schemas import MultiIntentDecision

    if model is None:
        model = _get_model().with_structured_output(MultiIntentDecision).ainvoke
    from orchestration.prompts.supervisor import DECOMPOSE_PROMPT

    messages = [
        SystemMessage(content=DECOMPOSE_PROMPT),
        _user_message(text),
    ]
    try:
        decision = await model(messages)
        if not isinstance(decision, MultiIntentDecision):
            raise TypeError("拆解返回类型非 MultiIntentDecision")
        intents = [
            {"kind": i.kind, "text": i.text, "priority": i.priority}
            for i in decision.intents
        ]
        return {"intents": intents, "emergency": decision.emergency,
                "degraded": False}
    except Exception as e:  # noqa: BLE001 - 拆解失败降级单意图（不中断会话）
        logger.warning(
            "intent decompose degraded: %s", e,
            extra={"event": "intent_decompose_degraded", "error": str(e)})
        return {"intents": [{"kind": _fallback_kind(text), "text": text,
                             "priority": 5}],
                "emergency": False, "degraded": True}


def _user_message(text: str):
    from langchain_core.messages import HumanMessage

    return HumanMessage(content=text)

model = _get_model()


async def _maintain_global_memory(state: ConsultState) -> dict | None:
    """全局汇总记忆维护: 主信箱超出滚动窗口(WINDOW_ROUNDS 轮)时, 把旧消息折叠进 global_summary。

    任何一步失败都降级为本轮不折叠(旧消息暂留, 下轮再试), 不影响主流程。
    """
    msgs = state["messages"]
    keep = recent_rounds(msgs, WINDOW_ROUNDS)
    fold_part = msgs[: len(msgs) - len(keep)]
    if not fold_part:
        return None
    if not all(getattr(m, "id", None) for m in fold_part):
        return None  # 存在无 id 消息无法 Remove, 降级跳过
    new_summary = await fold_messages(model, fold_part, state.get("global_summary"))
    if new_summary is None:
        logger.info("警告：全局记忆折叠失败，本轮跳过")
        return None
    logger.info(f"=== Supervisor 全局记忆折叠：{len(fold_part)} 条旧消息 -> global_summary（保留最近 {len(keep)} 条） ===")
    return {"messages": [RemoveMessage(id=m.id) for m in fold_part], "global_summary": new_summary}


async def supervisor_node(state: ConsultState) -> Command:
    # 每轮最先执行: 维护全局汇总记忆(主信箱滚动窗口), 各返回路径统一 merge 该 update
    mem_update = await _maintain_global_memory(state)

    # ---- 急症前置（multi-intent-orchestration：安全 > 流程完整性，可打断 appointing）----
    # 规则层 P0 红旗筛查（复用 triage 既有词表）：命中即清队直转分诊，
    # 优先级高于硬路由三段——预约流程中插入急症亦立即打断（spec 分支场景）。
    # need_emergency 已置位（triage 已判定）：直转急救终点，不再循环。
    from orchestration.sub_agent.triage_agent import pre_triage_check

    if state.get("need_emergency"):
        return Command(
            goto="emergency_response",
            update={**(mem_update or {}), "intent_queue": []},
        )
    _msgs = state.get("messages") or []
    _last = _msgs[-1] if _msgs else None
    if isinstance(_last, HumanMessage):
        _user_text = (_last.content if isinstance(_last.content, str)
                      else str(_last.content))
        if pre_triage_check(_user_text) == "P0":
            logger.warning(
                "emergency pre-check hit: break appointing & clear queue",
                extra={"event": "emergency_preempt"})
            return Command(
                goto="triage_agent",
                update={
                    **(mem_update or {}),
                    "intent_queue": [],  # 清队：原队列整体丢弃不留残队
                    "need_emergency": True,
                    "next_agent": "triage_agent",
                    "active_agent": "triage_agent",
                    "agent_turn_count": 0,
                },
            )

    # 硬路由：education_agent 判定无法以科普满足(检索未覆盖/涉及个人情况/越界)，强制进入症状采集
    # (采集完成后由下方 pending_triage 硬路由接续分诊, 形成采集 -> 分诊完整链路)
    if state.get("pending_symptom_collect"):
        return Command(
            goto="symptom_agent",
            update={
                **(mem_update or {}),
                "pending_symptom_collect": False,   # 消费掉标记
                "next_agent": "symptom_agent",
                "active_agent": "symptom_agent",
                "agent_turn_count": 0,
            },
        )

    # 硬路由：症状采集刚完成，强制去分诊
    if state.get("pending_triage"):
        return Command(
            goto="triage_agent",
            update={
                **(mem_update or {}),
                "pending_triage": False,       # 消费掉标记
                "next_agent": "triage_agent",
                "active_agent": "triage_agent",
            },
        )

    # 硬路由：权益预约流程进行中(rights_memory.appointing 未清空)，用户本轮回复大概率是流程输入(补信息/选门店/取消)，
    # 无条件回 rights_agent；若本轮内容与预约无关，rights_agent 会自动回落到查询流程处理
    if (state.get("rights_memory") or {}).get("appointing"):
        return Command(
            goto="rights_agent",
            update={
                **(mem_update or {}),
                "next_agent": "rights_agent",
                "active_agent": "rights_agent",
                "agent_turn_count": 0,
            },
        )

    # 第一次进入时没有 active_agent
    active = state.get("active_agent", "无")

    from config.settings import get_settings

    # ---- 回退分支：开关关闭走原 SupervisorDecision 单选路径（不发版回退）----
    if not get_settings().MULTI_INTENT_ENABLED:
        decision = await model.with_structured_output(SupervisorDecision).ainvoke([
            SystemMessage(content=SUPERVISOR_PROMPT.format(active_agent=active)
                          + background_block(state.get("global_summary"))),
            *recent_rounds(state["messages"]),
        ])
        if decision.route == "FINISH":
            return Command(goto="final_response", update={**(mem_update or {}), "next_agent": None})
        return Command(
            goto=decision.route,
            update={
                **(mem_update or {}),
                "next_agent": decision.route,
                "active_agent": decision.route,
                "agent_turn_count": 0,
            },
        )

    # ---- 多意图队列路径（multi-intent-orchestration 任务3）----
    # 新输入判定：尾部为用户消息（Agent 处理完尾部是 AI 消息 → 仅消化不拆解）
    msgs = state.get("messages") or []
    last = msgs[-1] if msgs else None
    has_new_input = isinstance(last, HumanMessage)
    queue = state.get("intent_queue") or []
    intent_total = state.get("intent_total", 0) or 0

    if has_new_input:
        text = last.content if isinstance(last.content, str) else str(last.content)
        decomposed = await decompose_intents(text)
        queue = arbitrate(decomposed["intents"], state,
                          emergency=decomposed["emergency"])
        intent_total = len(decomposed["intents"])
        logger.info(
            "multi-intent decomposed: total=%d emergency=%s degraded=%s queue=%d",
            intent_total, decomposed["emergency"], decomposed.get("degraded"),
            len(queue),
            extra={"event": "intent_decompose", "total": intent_total,
                   "emergency": decomposed["emergency"]})

    if not queue:
        # 队列空即收尾（FINISH 判断权收归代码：不再依赖 LLM 选 FINISH）
        return Command(goto="final_response", update={**(mem_update or {}), "next_agent": None})

    # 队首出队 → 路由（Command.update 原子合并：出队与路由一次性写回）
    head = queue[0]
    goto = KIND_TO_AGENT[head["kind"]]
    logger.info(
        "intent consumed: kind=%s remaining=%d", head["kind"], len(queue) - 1,
        extra={"event": "intent_consumed", "kind": head["kind"],
               "remaining": len(queue) - 1})
    return Command(
        goto=goto,
        update={
            **(mem_update or {}),
            "intent_queue": queue[1:],
            "intent_total": intent_total,
            "current_intent": head,
            "next_agent": goto,
            "active_agent": goto,
            "agent_turn_count": 0,
        },
    )

async def emergency_response_node(state: ConsultState) -> dict:
    return {"messages": [AIMessage(content=(
        "🚨 您的情况可能需要紧急处理，请立即拨打120或前往最近医院急诊科，不要延误。"
    ))]}


async def final_response_node(state: ConsultState) -> dict:
    # 收尾输入: 全局汇总记忆(背景) + 最近窗口轮次, 不再携带全量历史
    resp = await model.ainvoke([
        SystemMessage(content="基于以上对话，给用户一个简洁的最终回复。"
                      "若本轮处理了多个诉求，请按【主题】分段组织回复。"
                      + background_block(state.get("global_summary"))),
        *recent_rounds(state["messages"]),
    ])
    # ---- 多意图队列预告（multi-intent-orchestration 任务5：模板拼接零 LLM 成本）----
    queue = state.get("intent_queue") or []
    if queue:
        kind_labels = {"symptom": "症状处理", "education": "健康科普",
                       "rights": "权益与预约", "triage": "紧急分诊",
                       "weather": "出行查询", "chat": "其他问题"}
        pending = "、".join(kind_labels.get(i.get("kind"), "其他")
                            for i in queue)
        preview = f"\n\n（提示：接下来将为您继续处理——{pending}，无需重复描述您的问题。）"
        content = (resp.content if isinstance(resp.content, str)
                   else str(resp.content)) + preview
        resp = AIMessage(content=content)
    return {"messages": [resp]}

# 定义各个 Agent 节点
def router_node(state: MessagesState) -> dict:
    """路由节点：不做处理，只用于触发路由判断"""
    return {}

# 添加节点
def build_graph(checkpointer):
    g = StateGraph(ConsultState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("triage_agent", triage_agent_node)
    g.add_node("symptom_agent", symptom_agent_node)
    g.add_node("education_agent", education_agent_node)
    g.add_node("rights_agent", rights_agent_node)
    g.add_node("tool_agent", tool_agent_node)
    g.add_node("emergency_response", emergency_response_node)
    g.add_node("final_response", final_response_node)

    g.add_edge(START, "supervisor")
    g.add_edge("emergency_response", END)
    g.add_edge("final_response", END)

    return g.compile(checkpointer=checkpointer)

# # 构建图
# builder = StateGraph(MessagesState)

# # 编译图
# graph = builder.compile()

# def thinking_and_action(question: str) -> str:
#     user_msg = HumanMessage(content=question)
#     result = graph.invoke({"messages": user_msg})

#     if not result:
#         return "无法回答您的问题"

#     logger.info(f"图调用结果: {result}")
#     return result["messages"][-1].content