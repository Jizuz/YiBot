# 技术方案：Supervisor 多意图编排（multi-intent-orchestration）

## 上下文

- **上游工件**：`proposal.md`（评审通过，两项决策闭环：急症清队整体丢弃、新建轻量 tool_agent 节点）；`specs/multi-intent-orchestration/spec.md`（评审通过）；
- **上游方案文档**：《多意图编排技改.md》V1.0（仓库根目录，代码落点已核实）；
- **代码基线**：unify-gateway 交付版本，267 测试全绿；
- **改造对象**（全部位于编排层，精确落点）：
  - `orchestration/struct/schemas.py`：`SupervisorDecision`（route 单选）旁增 `MultiIntentDecision`；
  - `orchestration/struct/consult_state.py`：`ConsultState` 新增 2 字段；
  - `orchestration/supervisor.py`：`supervisor_node` 队列化 + `arbitrate` 纯函数；
  - `orchestration/sub_agent/`：新增 `tool_agent.py`（轻量节点）；
  - `orchestration/prompts/supervisor.py`：SUPERVISOR_PROMPT 重写；
  - `api/chat.py` / `api/openai_compat.py`：响应追加 `pending_intents`（仅 chat/agent JSON 路径）；
- **技术栈约束**：LangGraph（Command 条件路由、MessagesState、Checkpointer）、LangChain 结构化输出、既有 MCP 网关通道（`gateway_channel`）。

## 目标 & 非目标

✅ 技术目标
- 拆解/仲裁/消化/聚合四段职责清晰：拆解是唯一新增 LLM 调用点（每新输入 1 次，与原单选等量）；
- 仲裁为**纯函数**（无 IO、无状态依赖入参 state），全场景可测；
- `tool_agent` 节点零记忆槽、纯工具执行域（并行 tool calls 经既有 MCP 网关通道）；
- 回退开关 `MULTI_INTENT_ENABLED` 保留原单选路径为 fallback 分支；
- 基线 267 全绿零回归 + 新增用例全绿 + check_layering 通过。

❌ 本次不做的技术改造
- Agent 级并行（记忆槽并发写污染 + 回复组织不可控——方案否决记录）；
- 子 Agent 任何改动（私有记忆/业务逻辑/出口双写零感知）；
- 意图拆解结果缓存与依赖图（后续演进）；
- 前端 pending_intents 消费。

## 方案选型与对比

| 决策点 | 候选与结论 |
| ---- | ---- |
| 多意图执行模型 | A. **Agent 级串行 + 队列**（选用：记忆一致性、回复组织简单、复用既有循环）B. Agent 级并行（否决：记忆槽写冲突、多 Agent 回复竞争）C. 主意图 + 其余丢弃（现状，无显式保证） |
| 拆解位置 | A. **supervisor_node 内前置拆解**（选用：不增节点、拆解-仲裁-出队一跳完成）B. 独立拆解节点（多一跳、状态传递冗余）C. 各子 Agent 自拆（拆解重复调用、无统一队列） |
| 仲裁实现 | A. **规则层纯函数**（选用：确定性、注入免疫、一处可调）B. prompt 仲裁（LLM 波动、注入操纵 priority 可越权）C. 混合（复杂度无收益） |
| 只读意图执行域 | A. **新建 tool_agent 轻量节点**（评审已定：语义清晰、不污染子 Agent 记忆）B. 挂 rights_agent（工具域耦合业务 Agent） |
| FINISH 判定 | A. **队列空 = 收尾（代码判定）**（选用：判断权收归确定性代码，守卫更精确）B. LLM 选 FINISH（现状：多一次判断语义且可被诱导） |
| 拆解失败兜底 | A. **退化为单意图**（选用：等价改造前行为）B. 抛错收整轮（体验不可接受） |

## 架构设计

```mermaid
flowchart LR
    U[用户输入] --> SUP[supervisor_node]
    SUP --> MEM[全局记忆折叠<br/>既有，不变]
    SUP --> HR{硬路由三标记<br/>symptom_collect/triage/appointing}
    HR -- 命中 --> AGENTS
    HR -- 未命中 --> NEW{有新用户输入?}
    NEW -- 是 --> DEC[意图拆解<br/>MultiIntentDecision·结构化输出]
    NEW -- 否 --> ARB
    DEC --> ARB[arbitrate 纯函数<br/>白名单→急症清队→流程锁定→优先级→合并]
    ARB --> DQ[队首出队]
    DQ -- 业务意图 --> AGENTS[symptom/education/rights/triage<br/>子 Agent·串行·记忆槽]
    DQ -- 只读意图 --> TOOL[tool_agent 新节点<br/>parallel tool_calls<br/>→ MCP 网关通道并发]
    AGENTS --> SUP2[回 supervisor<br/>继续消化·无新输入不拆解]
    TOOL --> SUP2
    DQ -- 队列空 --> FIN[final_response<br/>分段聚合 + 队列预告 + pending_intents]
```

- **调用链**：单轮 N 意图 = 1 次拆解 + N 次（子 Agent 或 tool_agent）执行 + 1 次聚合——子 Agent 执行次数与现状逐轮消化等量，仅拆解与聚合为新增可控成本；
- **同步/异步拆分**：全链路同步编排（LangGraph 图内）；工具并行是节点内异步并发（模型 parallel tool_calls → LangChain 自动并发执行 → httpx.AsyncClient 并发请求网关）。

## 存储设计

### MySQL 表变更
- **无新表、无 DDL**：意图队列不是业务数据，是会话图状态（`ConsultState` 字段），经既有 Checkpointer（MySQL）随会话持久化；
- 旧会话兼容：`state.get("intent_queue") or []`——无字段即空队列，**零迁移**。

### Redis 缓存设计
- **无新增 Redis 键**：队列不进 Redis（会话态归 Checkpointer）；无缓存穿透面。

### 其他存储（按需）
- 无（观测事件走既有结构化日志体系 `event=arbitrate_result` 等）。

## 接口契约

### 对外（唯一变更：追加字段）
| 接口 | 变更 |
| ---- | ---- |
| `GET /chat/agent` 响应 | 追加 `pending_intents: list[str]`（剩余意图 kind 列表；空队列为 `[]`；既有字段不动） |
| OpenAI 兼容端点 | **不变**（流式 chunk 语义天然承载多意图分段；观测走日志/`pending_intents` 仅 JSON 路径） |

### 内部契约（编排层）
```python
# struct/schemas.py
class IntentItem(BaseModel):
    kind: Literal["symptom","education","rights","triage","chat","weather","other"]
    text: str
    priority: int  # 1..9

class MultiIntentDecision(BaseModel):
    intents: list[IntentItem]        # min_length=1
    emergency: bool = False
    reason: str

# supervisor.py
def arbitrate(intents: list[dict], state: dict) -> list[dict]:
    """纯函数五规则：白名单过滤 → 急症清队插顶（整体丢弃原队）→
    appointing 流程锁定 → priority 升序 → 同 kind 合并队首。"""

KIND_TO_AGENT = {"symptom": "symptom_agent", "education": "education_agent",
                 "rights": "rights_agent", "triage": "triage_agent",
                 "weather": "tool_agent", "chat": "final_response"}

# sub_agent/tool_agent.py
async def tool_agent_node(state) -> Command:
    """只读工具执行域：取队首意图原文 → 模型 bind 工具（queryWeather/
    get_nearby_stores 白名单）→ parallel tool_calls 并发执行 → 汇总一条
    AIMessage → 回 supervisor。零记忆槽写入。"""
```

- `SupervisorDecision` **保留**：`MULTI_INTENT_ENABLED=false` 时走原 `route` 单选分支（回退路径不发版）。

## 异步流程设计

- **不新增 MQ**：意图拆解、队列消化均为图内同步链路（会话请求-响应语义）；
- 并行工具执行：tool_agent 节点内 `asyncio` 并发（LangChain 执行 parallel tool_calls），无跨节点异步任务；
- 既有 Token 计量（回调 + 常驻 worker）自动覆盖拆解与 tool_agent 的模型调用，配额拦截语义不变。

## 分布式事务 & 一致性策略

无跨服务事务场景（编排层内演进）。一致性保障点：

| 一致性点 | 机制 |
| ---- | ---- |
| 队列出队原子性 | 出队写入 `Command.update`——LangGraph 节点 update 单次合并进 state，节点内无中间可见态 |
| 消费幂等 | 出队即写回 checkpoint（节点完成才落盘）；图重放从最近 checkpoint 恢复，队列与已消费意图一致 |
| 队列不丢失 | Checkpointer 持久化（thread_id 会话体系不变）；进程重启后队列存活 |
| 急症打断不留残队 | 仲裁清队为**整队替换写**（非逐项删），一次 update 原子生效 |
| 意图消费收敛 | `intent_total` 与消化数观测对账（埋点，最终相等） |

## 限流、熔断、降级

- **本变更不新增限流/熔断**：编排层复用既有入口限流（网关 auth 路由）与 LLM 容灾（model_provider 候选链）；
- 降级路径（三层）：
  1. 拆解失败/超时/解析异常 → 退化单意图（等价改造前行为，用户无感）；
  2. parallel tool_calls 模型不支持 → LangChain 自动串行执行（行为不破坏）；
  3. `MULTI_INTENT_ENABLED=false` → 原单选路由全路径回退。

## 数据迁移 & 灰度策略

- **零数据迁移**（无 DDL、无脚本；旧会话空队列语义兼容）；
- **灰度**：不设放量节奏（评审基线为终态直切），但三层天然灰度能力：
  - 按会话：存量会话旧状态照常走完（空队列兼容）；
  - 按开关：`MULTI_INTENT_ENABLED` 环境变量一键回退（config/settings.py 新增，默认 true）；
  - 按行为：拆解降级即回退到原语义（自愈式灰度）。

## 风险点、降级、回滚方案

> 回滚总原则：开关回退免发版；代码回退单 revert（编排层内聚，无外部契约破坏——仅追加字段）。

| 风险 | 影响等级 | 降级方案 | 回滚方式 |
| ---- | ---- | ---- | ---- |
| 拆解 LLM 误拆/漏拆 | 中 | 下轮完整输入仍可见（隐式消化兜底不失效）| 开关回退（原单选路径保留） |
| 拆解调用失败 | 低 | 自动退化单意图（异常捕获 + 降级日志） | 同上 |
| 仲裁规则与产品预期偏差 | 中 | 规则集中于纯函数一处调整 | 开关回退 / 单函数修正 |
| tool_agent 工具全失败 | 低 | 按既有工具失败话术返回，不阻塞队列继续消化 | 无需回滚（节点内聚） |
| 队列消化空转 | 低 | 守卫（队列空收尾）+ recursion_limit 兜底 | 既有机制 |
| 旧会话异常 | 低 | `or []` 空队列兼容（用例覆盖） | 兼容性修复即可 |

## 监控、日志、告警

- **结构化事件**（复用既有 JSON 日志 + trace_id 贯穿）：`arbitrate_result`（队首/长度/剔除项/打断标记）、`intent_decompose`（意图数/emergency）、`intent_decompose_degraded`（降级分类）、`intent_consumed`（kind 与剩余数）；
- **指标**：拆解降级率（分类突增告警）、意图类型分布、漏消化差值（intent_total − 已消化，应收敛 0）；
- **入口日志**：既有 `api_access` 中间件行 + 多意图轮次 trace_id 串联回复分段。

## 测试方案

- **单元测试（TDD 红→绿先行）**：
  - `arbitrate` 纯函数：白名单剔除/急症清队（打断 appointing 且不留残队）/流程锁定（appointing 中 rights 锁队首、其余顺延）/优先级排序/同 kind 合并/空输入/超 5 截断；
  - 拆解节点：结构化契约（Mock 模型返回 MultiIntentDecision）/解析异常退化单意图；
  - `supervisor_node`：新输入拆解+仲裁+出队路由、无新输入仅消化（**拆解调用次数 0 断言**）、队列空收尾、硬路由三段回归（原行为不变）、开关关闭走原路径；
  - `tool_agent`：并行工具调用结果汇总、单工具失败容错、零记忆槽写入断言；
  - `final_response` 聚合：分段组织 + 队列预告模板 + `pending_intents` 字段；
- **集成/e2e**（fakeredis + Mock 模型 + 桩网关通道）：单句三意图全消化分段回复；appointing 插急症打断（原队列不再消化断言）；注入伪造 kind 剔除；旧会话恢复；"然后呢"续问消化存量；
- **回归**：全量 pytest（267 基线 + 新增）全绿 + check_layering 通过 + 直连路径无影响。

## CR评审检查清单（blocker / 建议项，直接用于PR评审）

🔴 阻断项（不满足不能合并）
- `arbitrate` 为纯函数（无 IO/无全局态），五规则各有独立测试且边界（空输入/单意图/全剔除）覆盖；
- 急症打断语义正确：可打断 appointing、**原队列整体丢弃**（不留残队）、打断事件有测试断言；
- 白名单过滤防注入：非白名单 kind 剔除不路由 + 告警日志（用例含 `hack_admin` 类伪造）；
- 硬路由三标记行为回归：`pending_symptom_collect`/`pending_triage`/`appointing` 原断言全绿；
- 旧会话兼容：无 `intent_queue` 字段的 Checkpointer 状态恢复正常（用例覆盖）；
- 回退路径保留：`MULTI_INTENT_ENABLED=false` 走原 `SupervisorDecision.route` 分支且行为等价（用例覆盖）；
- 拆解降级：失败/超时/解析异常退化为单意图（不抛错中断会话）；
- Token 零浪费：无新输入时拆解调用次数为 0（Mock 断言）；
- `tool_agent` 零记忆槽写入（state diff 断言）；并行工具单失败不阻断其余；
- 队列出队原子性：出队写于 `Command.update`（节点内无中间写）；
- 全量测试绿 + check_layering 通过。

🟡 优化建议项（不阻塞合并，登记issue后续迭代）
- 意图消费收敛对账定时任务（现为埋点观测）；
- 拆解结果缓存（同句重发）；
- 队列消费进度用户可取消（"先别约了"出队操作）；
- `pending_intents` 前端消费与队列可视化；
- 意图依赖图（预约依赖核验结果）。

## 上线步骤

1. **合入前置**：全量测试绿 + 分层检查 + 仲裁/打断/兼容/回退四类阻断用例逐项自检；
2. **部署**：`MULTI_INTENT_ENABLED` 默认 true 随版本发布（原路径保留为 fallback 分支）；
3. **观测窗口**：拆解降级率、漏消化差值、arbitrate_result 分布——异常即开关回退（免发版）；
4. **收尾**：观测稳定后开关与降级路径保留（长期回退资产，不清理）。

## 方案备注

- 本变更编排层内聚：无外部契约破坏（唯一对外变更是响应追加字段）、无存储变更、无新依赖；
- 排期参考：任务 1（仲裁）与任务 2（schema）可并行先行，任务 3-5 串行，总量约 2-3 人日（含测试）；
- 与 in-progress 变更无交叠；与《多意图编排技改.md》§4 实现细节一致（该文档为本方案的上游设计稿）。
