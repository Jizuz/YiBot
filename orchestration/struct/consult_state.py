from typing import Annotated, TypedDict
from langgraph.graph import add_messages

class ConsultState(TypedDict):
    messages: Annotated[list, add_messages]
    user_id: int
    session_id: str              # 当前会话 ID(入口传入, 供子 Agent 使用)
    next_agent: str | None        # Supervisor 的路由决策
    need_emergency: bool          # 红旗标记
    summary: str | None           # 诊前摘要
    # 子 Agent 多轮相关
    active_agent: str | None      # 当前活跃的子 Agent
    agent_turn_count: int
    pending_triage: bool          # 症状采集完成后置 True
    pending_symptom_collect: bool # education_agent 判定需转症状采集(检索未覆盖/涉及个人情况/越界)时置 True(supervisor 硬路由消费)
    symptom_summary: str | None   # 采集到的症状总结，供分诊使用
    # 分层记忆
    global_summary: str | None   # Supervisor 全局汇总记忆: 主信箱超出滚动窗口的旧消息折叠而来(仅 supervisor 维护)
    rights_memory: dict | None   # rights_agent 私有记忆(仅 rights_agent 读写, supervisor 只读 appointing 做硬路由):
                                 # {summary: 历史折叠摘要, messages: 对话镜像, answered: 守卫标记, appointing: 预约槽位状态机}
    # S3 同构私有记忆（各槽仅对应 Agent 读写，Supervisor 不消费；结构 {summary, messages}）
    symptom_memory: dict | None      # symptom_agent 私有记忆（症状细节与采集进度折叠）
    education_memory: dict | None    # education_agent 私有记忆（已推荐主题与偏好折叠）
    triage_memory: dict | None       # triage_agent 私有记忆（历史分诊结论折叠）
    # ---- 多意图队列（multi-intent-orchestration）----
    intent_queue: list[dict]        # 待消化意图队列 [{kind, text, priority}]，仅 supervisor 读写（整队替换语义）
    intent_total: int               # 本轮输入拆解出的意图总数（观测/聚合用）
    current_intent: dict | None     # 队首意图（出队时传递给执行域，tool_agent 消费后清空）