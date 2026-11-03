# 提案：S3 同构私有记忆（symptom / education / triage）

## 背景动因

1. **窗口折叠造成子 Agent 记忆断层**：Supervisor 全局记忆把主信箱旧消息折叠进 `global_summary`（15 轮窗口，物理删除）。折叠摘要面向"调度与回复背景"，**症状采集细节、已推荐过的科普主题、历史分诊结论**等子 Agent 专属事实会在压缩中稀释——症状跨请求续问时（用户中途问了一句科普再回来），采集进度与已问维度可能已不在窗口内，导致重复追问。
2. **子 Agent 无私有上下文**：symptom / education / triage 三个子 Agent 当前直接消费 `state["messages"]`（主信箱），既受窗口折叠影响，也互相可见彼此的完整回复（education 长回复会污染 symptom 的采集上下文，token 成本无谓放大）。
3. **S2 模式已在 rights_agent 验证成熟**：`_init_mem / _sync_mirror / _fold_mirror / 统一出口双写` 的私有记忆模式（镜像 + 私有摘要 + 尾部保留覆盖槽位依赖）已随权益预约状态机 e2e 验证（架构文档 §2.1），本变更是将该模式**同构复制**到其余三个子 Agent——演进路线既定项（README §9 S3 / ARCHITECTURE §8.3）。

## 当前现状

- **S2 参考实现**（`orchestration/sub_agent/rights_agent.py`）：
  - 记忆结构 `{summary, messages, answered, appointing}` 挂 `ConsultState.rights_memory`，随 Checkpointer 跨请求存活；
  - 入口 `_sync_mirror` 把主信箱尾部新用户消息幂等补进私有镜像；出口 `_rights_emit` 回复**双写**（主信箱 + 私有镜像）；
  - `_fold_mirror`：镜像超 `PRIVATE_MSG_LIMIT=12` 条折叠头部进私有摘要（保留尾 `PRIVATE_KEEP_TAIL=8` 条；摘要失败降级丢弃头部保最新问答）；
  - 消费侧：prompt 输入 = 私有镜像 + `background_block(私有摘要)`。
- **三个目标 Agent 现状**：
  - `symptom_agent`：采集判断与追问输入 `*state["messages"]`（主信箱全量）；完成时产出 `symptom_summary` 供分诊（此机制保留）；
  - `triage_agent`：输入主信箱 + `symptom_summary`；自身无沉淀（历史分诊结论不可追溯）；
  - `education_agent`：检索 query 取最后一条用户消息，生成输入主信箱全量；**已推荐过的主题无记忆**（重复推荐风险）。
- **折叠基础设施可复用**（`orchestration/struct/memory.py`）：`fold_messages`（LLM 折叠，失败降级）、`background_block`、`recent_rounds`、窗口/上限常量。
- **依赖事实**：`FOLD_PROMPT` 当前面向全局医疗摘要；Checkpointer 持久化粒度为整个 state（新增记忆槽零迁移成本）；全局 Token 计量回调已覆盖全部 LLM 调用点（折叠调用自动计量）。

## 目标与非目标

✅ 本次目标（可验证、本次必须落地）

- G1【同构复制】symptom / education / triage 各自获得与 rights 同构的私有记忆槽（`symptom_memory` / `education_memory` / `triage_memory`）：镜像 + 私有摘要 + 超限折叠 + 跨请求持久化；
- G2【通用化收敛】私有记忆四件套（init/sync/fold/emit）从 rights_agent 上提至 `struct/memory.py` 通用实现，rights 改为调用（消除四份重复，单一事实源）；
- G3【消费侧切换】三个 Agent 的 LLM 输入改为「私有镜像 + 私有摘要背景」，不再直接消费主信箱全量（与其他 Agent 回复隔离，上下文聚焦 + token 收敛）；
- G4【领域定制摘要】三个 Agent 各自的折叠摘要带领域侧重：symptom 侧重症状细节与采集进度、education 侧重已推荐主题与用户偏好、triage 侧重分诊结论与依据；
- G5【行为不回退】三链路 e2e 回归（问诊/科普/权益）行为不劣化；既有 106 项测试保持全绿。

❌ 非目标（明确本次不做，控制范围蔓延，后续迭代）

- S4 类型化记忆（`rights_memory` 等 dict 升级 Pydantic 模型，schema 校验前置）——独立变更；
- 跨会话用户健康画像（`user_profile` 表、既往分诊史/过敏史聚合）——长期规划（ARCHITECTURE §8.3）；
- Supervisor 路由决策消费三个新记忆槽（现状硬路由/关键词+结构化决策已够用，新槽暂无路由必需字段）；
- chit_chat / search_agent 的记忆接入（未挂载路由的预留 Agent）；
- 全局窗口 `WINDOW_ROUNDS` / 私有上限常量的调参。

## 能力清单

### 新增能力

- `agent-private-memory`：子 Agent 私有记忆——symptom/education/triage 与 rights 同构的「对话镜像 + 领域摘要 + 超限折叠」私有记忆；跨请求持久化；各 Agent 消费私有上下文（隔离其他 Agent 回复）。

### 修改已有能力

- （无主规格库能力可改——`prod-arch-refactor` 变更未归档；本能力独立成规格。）

### 下线移除能力（无则删除本段）

- （无。）

## 纳入范围 / 排除范围

### 纳入范围

- `orchestration/struct/memory.py`：通用私有记忆四件套（init/sync/fold/emit）+ 领域定制折叠 Prompt（symptom/education/triage 三个侧重模板）；
- `orchestration/struct/consult_state.py`：新增三个记忆槽字段（带注释约定读写权限）；
- `orchestration/sub_agent/{symptom,triage,education}_agent.py`：接入四件套 + 消费侧切换（私有镜像 + 摘要背景）；
- `orchestration/sub_agent/rights_agent.py`：改为调用通用四件套（行为等价，纯重构）；
- 单元测试：四件套通用逻辑（同步幂等/折叠降级/尾部保留/双写）+ 三个 Agent 接入行为；
- e2e 回归记录：三链路行为对照（问诊断点续问/科普不重复推/分诊结论沉淀三场景脚本）。

### 排除范围

- S4 类型化、跨会话画像、chit_chat/search 接入、常量调参（见"非目标"）；
- Supervisor 折叠逻辑（`global_summary` 维护）与全局窗口机制的任何变更；
- `symptom_summary → triage` 传递机制变更（保留现状，私有记忆为增量）；
- 记忆相关的可观测指标建设（登记 issue：记忆折叠次数/降级率指标）。

## 依赖项

- 上游已就绪：`struct/memory.py` 折叠基础设施、Checkpointer 整态持久化（新槽零迁移）、token 计量全局回调（折叠调用自动入账）；
- 无外部服务/表结构/配置变更；无前端配合项。

## 待确认问题

1. **triage 私有记忆的消费时机**：triage 通常一轮出结论（P0~P3），私有记忆对它的价值主要是「历史分诊结论沉淀」（同会话内二次问诊可对照）。是否本次即切换其输入（收益薄、改动小）？默认：**接入并切换**（同构完整，避免模式不一致）。
2. **折叠摘要领域定制的颗粒度**：为三个 Agent 各写一个折叠 Prompt（3 份新模板，记忆价值最大化）vs 共用现有 FOLD_PROMPT（零新模板，摘要无侧重）。默认：**各写一份**（G4），若评审认为维护成本高可退为共用。
3. **education 检索 query 是否结合私有摘要**（多轮指代消解「那这个药呢」）：属检索质量范畴（ARCHITECTURE §8.4 查询改写），本次**不做**，仅登记 issue——确认此边界。

## 初步风险预判

- **上下文切换风险**：三 Agent 从"可见全部对话"变为"私有视图"，极端场景（用户在 education 中表述的症状信息对 symptom 有价值）信息可能减少——缓解：私有镜像**同步全部用户消息**（用户侧信息不丢），仅隔离其他 Agent 的 AI 回复；且 symptom_summary 跨 Agent 传递机制保留；
- **折叠成本**：新增 3 个折叠点 = 超限时多 3 类 LLM 调用（计量已覆盖、成本可控：私有上限 12 条，折叠低频）；
- **摘要失败降级**：丢弃头部消息的既有降级语义保留（保最新问答）；
- **rights 重构回归风险**：四件套上提为纯等价重构，以既有行为快照测试兜底；
- 平移纪律：本变更为逻辑增强（非目录平移），CR 按"逻辑变更需测试先行"把关。

## 验收信号

- **同构四件套**：`struct/memory.py` 通用实现被 4 个 Agent 共用；rights 行为等价（重构前后 e2e 权益链路输出一致）；
- **断点续问**：symptom 采集中途切走（问科普）再切回，已问维度不重复追问（e2e 脚本断言）；
- **科普不重复推**：同会话两次相近科普提问，第二次回复引用已推主题/不重复推荐（e2e 场景）；
- **分诊结论沉淀**：同会话二次分诊时 triage 可见历史结论（prompt 输入含私有摘要背景，单测断言）；
- **隔离生效**：三个 Agent 的 LLM 输入不再包含其他 Agent 的 AI 回复（单测断言输入构造）；
- **持久化**：记忆槽随 Checkpointer 跨请求存活（集成测试：两轮请求间记忆保持）；
- **质量门**：pytest 全绿（106 + 新增）；三链路 e2e 回归通过；折叠调用 token 入账正常。
