# 提案：Supervisor 多意图编排（拆解队列 + 规则层仲裁 + 聚合回复）

## 背景动因

1. **多意图输入依赖隐式跨轮消化，无显式保证**：用户单句含多意图（"我头疼，帮我约洁牙，这天气适合出门吗"）时，`SupervisorDecision.route` 单选主意图路由，次意图是否被消化取决于下一轮 LLM 是否"记得"——意图优先级完全靠 LLM 单次判断，存在漏消化风险；
2. **响应节奏割裂**：一轮只回一个子 Agent 的内容，用户对第二/第三意图的回复要等图再转一轮，且回复中不预告剩余意图，用户可能重述造成冗余 Token；
3. **互不依赖的只读意图无法并行**：查天气/查门店类 MCP 工具调用天然可并发，当前串行消化拉长响应链路；
4. **安全与流程语义未在意图调度层显式建模**：急症意图是否插队、预约流程中插入新意图如何处理，当前由硬路由状态标记间接保障，无统一仲裁点。

需求来源：《多意图编排技改.md》V1.0（仓库根目录，含完整方案与代码落点分析）。

## 当前现状

- 编排层现状（代码事实）：`SupervisorDecision` 为 route 单选 + reason（`orchestration/struct/schemas.py`）；`supervisor_node` 三段硬路由（`pending_symptom_collect`/`pending_triage`/`rights_memory.appointing`）+ LLM 结构化路由 + FINISH 收尾（`orchestration/supervisor.py`）；
- 死循环守卫（无新用户输入的重复路由收尾）+ `recursion_limit` 兜底；
- 分层记忆（全局折叠 + 四子 Agent 同构私有记忆）、Checkpointer 跨请求持久化、12 Prompt 集中管理均为既有机制；
- 基线：unify-gateway 交付后 **267 测试全绿**，多意图消化目前实际可用（跨轮隐式）但不可观测、不可控。

## 目标与非目标

✅ 本次目标（可验证、本次必须落地）
- Supervisor 决策升级为**结构化多意图拆解**（`MultiIntentDecision`：intents[] + emergency 标记），多意图从隐式跨轮变**显式队列语义**（state 持久化）；
- **规则层仲裁**（硬编码纯函数，不受 LLM 波动影响）：白名单过滤（防注入伪造意图域）、急症插队（可打断 appointing：安全 > 流程完整性）、流程锁定（appointing 中 rights 锁定队首防漂移）、语义优先级排序；
- 消化执行：Agent 级保持串行（记忆一致性）；只读工具级并行（parallel tool calls 经 MCP 网关通道并发）；
- 聚合回复：多意图分段呈现 + 剩余队列预告（"接下来为您处理…"）；接口响应追加 `pending_intents` 观测字段；
- 既有硬路由三标记、守卫、分层记忆、配额**零破坏**（交互矩阵对齐）；回退开关 `MULTI_INTENT_ENABLED`。

❌ 非目标（明确本次不做，控制范围蔓延，后续迭代）
- Agent 级并行（多 Agent 同时回复）——记忆并发写污染与回复组织复杂度远超收益；
- 意图分类模型训练/微调（LLM 结构化输出 + 规则白名单已满足）；
- 跨会话意图持久化产品化（队列随 Checkpointer 存活即可）；
- 意图依赖图、队列消费进度用户可取消、拆解缓存（登记为后续演进）；
- 编排层之外的任何改动（鉴权/网关/MCP 通道/子 Agent 业务逻辑不动，子 Agent 仅消费既有 state 字段）。

## 能力清单

### 新增能力
- `multi-intent-orchestration`：多意图编排——单句输入拆解为优先级意图队列，规则层仲裁（急症插队/流程锁定/白名单过滤），Agent 串行消化 + 只读工具并行，聚合分段回复与队列预告

### 修改已有能力
- （无：编排路由能力本次为升级新增能力建模，不修改既有已发布能力语义——硬路由/守卫行为作为新能力的前置约束在 spec 中声明兼容）

### 下线移除能力
- （无）

## 纳入范围 / 排除范围

### 纳入范围
- **schema**：`MultiIntentDecision`/`IntentItem`（`struct/schemas.py` 新增，`SupervisorDecision` 保留为回退路径）；
- **state**：`intent_queue`/`intent_total`（`struct/consult_state.py` 新增，整队替换语义，旧会话 `or []` 兼容）；
- **编排**：`arbitrate` 仲裁纯函数（五规则，急症清队=整体丢弃）+ `supervisor_node` 队列化改造（硬路由段原样保留）+ 守卫条件升级（队列空=收尾）+ **新增轻量 `tool_agent` 节点**（weather 等只读工具意图的执行域，parallel tool calls 并发，不参与记忆槽）；
- **出口**：`final_response` 分段聚合 + 队列预告模板 + `/chat/agent` 与 OpenAI 兼容端点追加 `pending_intents` 字段；
- **prompt**：SUPERVISOR_PROMPT 由"单选路由"改"意图拆解"指令（集中管理版本化）；
- **开关**：`MULTI_INTENT_ENABLED`（false = 原单选路由路径，回退不发版）；
- **测试**：TDD 全场景（仲裁纯函数/拆解兜底/节点改造/e2e 三意图/急症打断/注入剔除/旧会话兼容）。

### 排除范围
- 子 Agent 内部业务逻辑与其私有记忆结构（零感知、零改动）；
- 网关/鉴权/MCP 通道/配额计量（多意图为编排层内部演进）；
- 前端 Chatte 适配（`pending_intents` 为追加字段，前端可后续消费）；
- P5+ 既有规划项（CI/CD、OTel 等正交演进）。

## 依赖项

- 基线：unify-gateway 变更交付版本（267 测试全绿；SupervisorDecision/硬路由/守卫结构为其交付态）；
- 模型能力：GLM 结构化输出（既有 `with_structured_output` 链路）+ parallel tool calls 支持（GLM 4 系列支持，不可用时自动退化为串行工具调用，无破坏）；
- 无新增外部依赖（不引入新库/新服务）；
- 与 in-progress 变更 llm-failover / prod-arch-refactor 无任务交叠（不动模型容灾与生产化归位项）。

## 待确认问题

<!-- 已全部闭环（2026-11-22 评审确认），无遗留待确认问题 -->

- **急症清队策略**：✅ 已确认——按技改文档建议：`appointing` 中出现急症时原队列**整体丢弃**（清队插顶，重述成本低 vs 安全）；仲裁规则②按此实现，e2e 断言"打断后原队列不再消化"；
- **weather 意图归属**：✅ 已确认——**新建轻量 tool_agent 节点**（语义清晰的只读工具执行域，图结构 +1 节点）：weather/门店查询类只读意图路由至此，节点内启用 parallel tool calls 并发执行 MCP 工具后直接产出结果消息（不参与子 Agent 记忆槽），KIND_TO_AGENT 映射 weather → tool_agent。

## 初步风险预判

- 拆解 LLM 误拆/漏拆 → schema 约束 + 下轮完整输入仍可见（隐式消化兜底不失效）+ 解析失败退化单意图；
- 多意图长链路 Token 成本 → 消化复用既有子 Agent 调用（拆解 1 次 = 原单选 1 次，不增量）；守卫防队列空转；
- 与硬路由交互复杂 → 交互矩阵（技改文档 §4.5）作为 spec 兼容声明与验收依据；
- 灰度/回滚 → `MULTI_INTENT_ENABLED` 开关 + 旧会话 state 兼容，天然支持按会话灰度。

## 验收信号

- **功能**：单句三意图（头疼+约洁牙+天气）→ 全部消化、分段回复、（跨轮时）队列预告；无新输入仅"然后呢"→ 消化存量队列且不调拆解 LLM；
- **安全**：appointing 中插新意图不打断流程；插红旗症状立即打断转分诊；注入伪造 kind（如 `hack_admin`）被剔除不路由且日志告警；
- **兼容**：旧会话（无 intent_queue 字段）恢复正常；硬路由三标记行为回归全绿；`MULTI_INTENT_ENABLED=false` 走原路径行为等价；
- **质量**：pytest 全量全绿（267 基线 + 新增用例）+ check_layering 通过。
