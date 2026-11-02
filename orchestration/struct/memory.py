"""分层记忆工具: 滚动窗口 + 摘要折叠(Supervisor 全局记忆与子 Agent 私有记忆共用)。"""
from langchain_core.messages import HumanMessage, SystemMessage

# 主信箱(ConsultState.messages)保留的最近轮数, 1 轮 = Human + AI, 旧消息由 Supervisor 折叠进 global_summary
WINDOW_ROUNDS = 15
# 子 Agent 私有镜像消息条数上限, 超过则把头部折叠进私有摘要
PRIVATE_MSG_LIMIT = 12
# 折叠时私有镜像保留的尾部条数(保证覆盖"上一问 + 最新答"等槽位抽取依赖)
PRIVATE_KEEP_TAIL = 8

FOLD_PROMPT = """你是对话记忆管理器。请把【已有摘要】与【待归档对话】合并为一份新的摘要，供后续对话的调度与回复作背景参考。

要求：
- 保留全部事实性信息：用户姓名/手机号等身份信息、症状描述与采集进度、分诊结论、已查询到的权益及结果、预约办理进度（权益名、门店、日期、是否完成）、用户明确表达的偏好
- 保留时间线与当前进行中的事项
- 丢弃寒暄、重复与无关细节
- 用第三人称中文简洁陈述，不超过300字

【已有摘要】
{existing}

【待归档对话】
{conversation}"""


def recent_rounds(msgs: list, k_rounds: int = WINDOW_ROUNDS) -> list:
    """取最近 k_rounds 轮消息（保证以 Human 开头，轮次完整），供路由/收尾等轻量调用作输入。"""
    limit = k_rounds * 2 + 2
    tail = msgs[-limit:] if len(msgs) > limit else list(msgs)
    for i, m in enumerate(tail):
        if isinstance(m, HumanMessage):
            return tail[i:]
    return tail


def _fmt_msg(m) -> str:
    role = "用户" if isinstance(m, HumanMessage) else "助手"
    return f"{role}: {m.content}"


async def fold_messages(model, fold_part: list, existing_summary: str | None, fold_prompt: str | None = None) -> str | None:
    """把 fold_part 归档进摘要，返回新摘要；空输入或失败返回 None 之外的降级由调用方处理。

    fold_prompt 缺省用全局 FOLD_PROMPT（Supervisor/沿用方不变）；
    子 Agent 私有记忆传入领域侧重模板。
    """
    if not fold_part:
        return existing_summary
    conversation = "\n".join(_fmt_msg(m) for m in fold_part)
    try:
        resp = await model.ainvoke([
            SystemMessage(content=(fold_prompt or FOLD_PROMPT).format(
                existing=existing_summary or "（暂无）",
                conversation=conversation,
            )),
        ])
        return resp.content
    except Exception:
        return None


def background_block(summary: str | None, title: str = "会话背景摘要（此前对话的记忆）") -> str:
    """把摘要格式化为可拼进 System Prompt 的背景段；无摘要返回空串。"""
    return f"\n\n## {title}\n{summary}" if summary else ""


# ==================== 子 Agent 私有记忆四件套（S3，spec: agent-private-memory） ====================
# 自 rights_agent 同构上提（等价语义），四函数为全子 Agent 私有记忆的唯一实现来源。

import logging  # noqa: E402

_logger = logging.getLogger("yibot.memory")


def init_private_memory(state, slot: str, defaults: dict | None = None) -> dict:
    """① 幂等初始化私有记忆槽：缺失/类型异常重置为默认结构，存在则补缺键。"""
    base = {"summary": None, "messages": []}
    if defaults:
        base.update(defaults)
    mem = state.get(slot) if hasattr(state, "get") else None
    if isinstance(mem, dict):
        for key, value in base.items():
            mem.setdefault(key, value)
        return mem
    return dict(base)


def sync_private_mirror(mem: dict, state) -> dict:
    """② 把主信箱中尚未入镜的用户消息按原序补进私有镜像（按消息 id 幂等去重）。

    语义对齐 spec"镜像含全部用户消息"（S3 对齐修正）：原 rights 实现
    仅取"最后一条 AI 之后"的尾段，用户消息被其他子 Agent 回复分隔时会漏同步
    （如：采集问→科普问答→继续描述症状，首条症状问句丢失）。修正为全量
    用户消息差集同步——rights 随通用件一并获得该缺陷修复（其等价范围为
    无分隔场景；分隔场景属缺陷修复而非行为变化，见 design 修订记录）。
    """
    msgs = state["messages"]
    existing_ids = {
        getattr(m, "id", None) for m in (mem.get("messages") or [])
    } - {None}
    fresh = [
        m for m in msgs
        if isinstance(m, HumanMessage) and getattr(m, "id", None) not in existing_ids
    ]
    if fresh:
        mem["messages"] = (mem.get("messages") or []) + fresh
    return mem


async def fold_private_mirror(mem: dict, model, fold_prompt: str, agent_name: str) -> None:
    """③ 私有镜像超限时把头部折叠进私有摘要(失败降级丢弃头部，保住最新问答)。"""
    msgs = mem.get("messages") or []
    if len(msgs) <= PRIVATE_MSG_LIMIT:
        return
    head, tail = msgs[:-PRIVATE_KEEP_TAIL], msgs[-PRIVATE_KEEP_TAIL:]
    new_summary = await fold_messages(model, head, fold_prompt, mem.get("summary"))
    logger = _logger.getChild(agent_name)
    if new_summary is None:
        logger.warning(
            "%s 私有记忆摘要失败，降级直接丢弃较旧消息", agent_name,
            extra={"event": "private_fold", "agent": agent_name, "degraded": True,
                   "folded": len(head)},
        )
    else:
        logger.info(
            "%s 私有记忆折叠 %d 条", agent_name, len(head),
            extra={"event": "private_fold", "agent": agent_name, "degraded": False,
                   "folded": len(head)},
        )
        mem["summary"] = new_summary
    mem["messages"] = tail


def append_to_mirror(mem: dict, ai_msg) -> dict:
    """④ 出口双写底层：把本 Agent 回复追加进私有镜像。"""
    (mem.setdefault("messages", [])).append(ai_msg)
    return mem


def private_messages(mem: dict, prompt: str, summary_title: str) -> list:
    """消费侧单一来源：[System(主prompt + 私有摘要背景)] + 私有镜像（不含他 Agent 回复）。"""
    return [
        SystemMessage(content=prompt + background_block(mem.get("summary"), summary_title)),
        *(mem.get("messages") or []),
    ]


# ---- 领域折叠模板（S3：领域侧重；rights 继续使用 FOLD_PROMPT，行为不变） ----

SYMPTOM_FOLD_PROMPT = """你是症状采集记忆管理器。请把【已有摘要】与【待归档对话】合并为一份新的摘要，供症状采集延续使用。

要求：
- 重点保留症状事实：部位、性质、时长、频率、诱因、伴随症状、严重程度变化、已用药与效果
- 保留采集进度：已确认维度、待确认维度、当前追问到哪一步
- 保留用户身份相关表述与时间线
- 丢弃寒暄与重复
- 用第三人称中文简洁陈述，不超过300字

【已有摘要】
{existing}

【待归档对话】
{conversation}"""

EDUCATION_FOLD_PROMPT = """你是健康科普服务记忆管理器。请把【已有摘要】与【待归档对话】合并为一份新的摘要，供科普服务延续使用。

要求：
- 重点保留已推荐过的科普主题与要点（避免重复推荐）
- 保留用户健康关注点、知识偏好与理解水平线索
- 保留检索未覆盖而转分诊的问题（后续不再重复尝试同题科普）
- 丢弃寒暄与重复
- 用第三人称中文简洁陈述，不超过300字

【已有摘要】
{existing}

【待归档对话】
{conversation}"""

TRIAGE_FOLD_PROMPT = """你是分诊记录管理器。请把【已有摘要】与【待归档对话】合并为一份新的摘要，供后续分诊对照使用。

要求：
- 重点保留历史分诊结论：紧急级别、推荐科室、行动建议与判断依据
- 保留结论间的变化与原因（用户补充信息后级别调整等）
- 保留用户对结论的反馈（是否已就医、是否认可）
- 丢弃寒暄与重复
- 用第三人称中文简洁陈述，不超过300字

【已有摘要】
{existing}

【待归档对话】
{conversation}"""
