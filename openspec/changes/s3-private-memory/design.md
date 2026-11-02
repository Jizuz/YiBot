# 技术方案：S3 同构私有记忆（symptom / education / triage）

## 上下文

**关联产物**：`s3-private-memory/proposal.md` + `specs/agent-private-memory/spec.md`（均已评审通过，三个待确认问题口径已落定：triage 接入并切换 / 折叠摘要领域定制 / education 检索结合摘要不做）。

**代码基线关键事实**（设计依据，2026-11-02）：
- **S2 四件套**（`orchestration/sub_agent/rights_agent.py`）：
  - 节点入口（:348-349）：`mem = _sync_mirror(_init_mem(state), state)` → `await _fold_mirror(mem)`——**折叠在入口、同步之后**触发（低频：达 12 条才折叠）；
  - 消费（:416-417）：生成输入 = 主 prompt + `background_block(global_summary)` + `background_block(mem.summary, title="此前权益服务记录摘要")` + 私有镜像；
  - 出口 `_rights_emit`：回复 append 进镜像 + update 双写 `{"messages":[ai_msg], "rights_memory": mem}`；
  - 折叠降级：摘要失败丢弃头部、保留尾 8 条、WARN 日志。
- **全局侧**（`orchestration/supervisor.py`）：主信箱 15 轮窗口，窗口外 `RemoveMessage` 物理删除折叠进 `global_summary`；路由输入 = 摘要背景 + `recent_rounds`——**本变更零改动**。
- **三个目标 Agent 现状出口清单**（双写改造必须全覆盖，漏写=记忆断层）：
  - symptom：① 硬上限总结→supervisor ② 追问→`__end__` ③ 采集完成→supervisor（共 3 个 Command 出口；另有 `should_continue_collecting` 判断器输入）；
  - triage：① P0 规则前置→emergency ② P0 LLM→emergency ③ P1~P3→supervisor（3 个出口）；
  - education：① 检索未覆盖 handoff→symptom ② 越界 handoff ③ 需就医 handoff ④ 正常→supervisor（4 个出口，handoff 回复同样是本 Agent 产出须入镜）。
- **既有基建**：`struct/memory.py` 的 `fold_messages/background_block` 与常量；`model_provider` 懒代理（`set_model` 可注入 mock）；token 计量全局回调自动覆盖折叠调用。

## 目标 & 非目标

✅ 技术目标
- 四件套单一来源通用化（struct/memory.py），rights 等价切换；
- 三 Agent 全部出口双写覆盖、消费侧切私有视图（`*state["messages"]` 在三文件内清零）；
- 领域折叠模板 ×3（领域侧重、≤300 字）；
- 节点级"两轮模拟"测试法：不依赖真实图/Checkpointer 验证记忆跨调用延续。

❌ 本次不做的技术改造
- S4 类型化（dict→Pydantic）；跨会话画像；Supervisor 消费新槽；chit_chat/search 接入；常量调参；education 检索 query 改写；记忆指标建设（登记 issue）。

## 方案选型与对比

| # | 决策点 | 候选与对比 | 选型（结论） |
| - | ------ | ---------- | ------------ |
| 1 | 四件套形态 | A. 模块级函数（init/sync/fold/append）+ dict 载体：与 rights 现状同构，零迁移；B. MemoryStore 类封装：更 OO 但 rights 需改造记忆结构，违背"等价重构"红线 | **A：函数集**（rights 的 `_rights_emit` 业务出口保留，仅底层镜像 append 换通用件） |
| 2 | 领域折叠模板位置 | A. `struct/memory.py` 与 FOLD_PROMPT 同处（记忆域内聚）；B. `orchestration/prompts/`（Agent 主 prompt 集中地） | **A**：折叠模板属记忆机制非业务对话 prompt；rights 继续用 FOLD_PROMPT（不动其行为） |
| 3 | 折叠触发时机 | A. 节点入口（sync 后）——rights 现状：本 Agent 即将消费记忆前先收敛；B. 出口后（emit 前）：消费用的是未折叠态 | **A：入口折叠**（同构；且消费输入长度可控） |
| 4 | 消费侧输入构造 | A. 通用 helper `private_messages(mem, prompt, summary_title)`；B. 各 Agent 手拼 | **A**：单一来源，配合测试锁定"不含他 Agent 回复" |
| 5 | 槽位命名与结构 | A. `symptom_memory/education_memory/triage_memory`，结构 `{summary, messages}`（rights 另有 answered/appointing 业务位） | **A**：同构最小集；业务专用字段留给各 Agent 自行扩展位（dict 天然支持） |
| 6 | 折叠 await 时机 | A. 节点内 await（同步阻塞当轮，rights 现状，低频）；B. create_task 后台折叠（镜像是私有副本无并发写者，但下一轮消费可能读到未折叠态） | **A：await 同步折叠**（行为确定性优先；折叠低频不构成延迟瓶颈） |
| 7 | 测试策略 | A. 节点级两轮模拟：第一次 `node(state)` 取 update 合并进 state 再调第二次，验证记忆延续（免真实 Checkpointer/图构建）；B. MemorySaver 集成建图（需 mock 全部结构化输出路由，脆） | **A 为主**，真图集成归 e2e 回归 |
| 8 | **sync 语义（S3 实施中对齐修正）** | A. 原 rights 尾段语义（"最后一条 AI 之后"）：用户消息被他 Agent 回复分隔时漏同步，违反 spec"镜像含全部用户消息"；B. 全量用户消息按 id 差集同步（保序幂等） | **B**（spec 为权威；rights 随通用件获得缺陷修复——等价范围限定为无分隔场景，分隔场景属缺陷修复，rights 特征测试已补断言） |

## 架构设计

**记忆数据流（每个子 Agent 同构）**：

```mermaid
flowchart LR
    U[用户消息] -->|M1 主信箱 add_messages| SUP[Supervisor<br/>全局折叠 global_summary]
    SUP -->|路由| N[子 Agent 节点入口]
    N --> A1["① init（幂等补默认值）"]
    A1 --> A2["② sync（尾部新用户消息按 id 幂等入镜）"]
    A2 --> A3["③ fold（镜像&gt;12 条：头部并入领域摘要，保尾 8；失败降级）"]
    A3 --> A4["④ 消费 private_messages()：<br/>主 prompt + 私有摘要背景 + 镜像<br/>（不含他 Agent 回复）"]
    A4 --> A5["⑤ 业务处理（追问/检索/分级）"]
    A5 --> A6["⑥ 出口双写：append 镜像 + update 槽位持久化"]
    A6 -->|Checkpointer 整态持久化| NEXT[下一请求恢复]
```

**模块改动清单**：

```
orchestration/
├── struct/
│   ├── memory.py            # 【核心】四件套通用化 + 3 份领域折叠模板 + private_messages()
│   │   ├── init_private_memory(state, slot) -> dict          # 原 _init_mem 通用化
│   │   ├── sync_private_mirror(mem, state) -> dict           # 原 _sync_mirror 平移
│   │   ├── fold_private_mirror(mem, model, fold_prompt, agent_name) -> None
│   │   │                                                    # 原 _fold_mirror 参数化（prompt/名称）
│   │   ├── append_to_mirror(mem, ai_msg) -> dict             # 原 _rights_emit 底层抽取
│   │   ├── private_messages(mem, prompt, summary_title) -> list
│   │   │                                                    # 消费侧单一来源
│   │   └── SYMPTOM/EDUCATION/TRIAGE_FOLD_PROMPT              # 领域侧重模板（rights 继续用 FOLD_PROMPT）
│   └── consult_state.py     # +3 槽位字段（注释约定读写权限）
└── sub_agent/
    ├── symptom_agent.py     # 3 出口双写 + 消费切换 + 判断器输入切私有视图
    ├── triage_agent.py      # 3 出口双写 + 消费切换（symptom_summary 拼接保留）
    ├── education_agent.py   # 4 出口双写（含 handoff）+ 消费切换（检索 query 不变）
    └── rights_agent.py      # 四件套改调通用件（纯等价，_rights_emit 业务出口保留）
```

**rights 等价重构细则**：`_init_mem/_sync_mirror/_fold_mirror` 删除改调通用件；`_rights_emit` 内镜像 append 改 `append_to_mirror`；其余（answered/appointing/状态机/全部 prompt）**零 diff**。

**三 Agent 消费切换细则**（`*state["messages"]` 全部替换）：
- symptom：追问输入 = `private_messages(mem, SYMPTOM_PROMPT.format(...), "此前症状采集记录摘要")`；硬上限总结与 `should_continue_collecting` 判断器同切（判断器上下文 = 镜像 + 当前 resp）；
- triage：输入 = `SystemMessage(TRIAGE_PROMPT + symptom_summary 段)` + `background_block(mem.summary, "此前分诊记录摘要")` + 镜像；
- education：生成输入 = `EDUCATION_PROMPT` + 检索资料段 + `background_block(mem.summary, "此前科普服务记录摘要")` + 镜像；检索 query 仍取主信箱最后一条用户消息（行为不变）。

## 存储设计

### MySQL表变更
- **无**（记忆栖身图状态，随 Checkpointer 既有 `checkpoints` 表整态序列化；旧会话无新槽 → init 幂等补默认值）。

### Redis缓存设计
- **无新增键**（折叠调用经既有全局 Token 计量入 `quota:llm:*`）。

### ES/其他存储（按需）
- 不涉及。

## 接口契约（内部函数，无 HTTP 变更）

```python
# orchestration/struct/memory.py（模块级公开函数）
init_private_memory(state, slot, defaults=None) -> dict   # 幂等初始化/容错
sync_private_mirror(mem, state) -> dict                   # 全量用户消息差集同步（按 id 幂等；
                                                          # S3 修正：原尾段语义漏分隔用户消息）
fold_private_mirror(mem, model, fold_prompt, agent_name)  # 超限折叠/失败降级（async）
append_to_mirror(mem, ai_msg) -> dict                     # 出口镜像追加
private_messages(mem, prompt, summary_title) -> list      # [System(prompt+摘要背景), *镜像]
```

## 异步流程设计（无 MQ，进程内）

| 流程 | 触发 | 实现 | 失败策略 |
| ---- | ---- | ---- | -------- |
| 私有折叠 | 节点入口、镜像>12 条 | `await fold_messages(...)`（同步 await，同 rights 现状） | WARN 日志 + 丢弃头部保尾 8 条（对用户无感） |
| 出口双写 | 每个 Command 出口 | update dict 内联（图原子应用） | 无独立失败面 |
| 折叠计量 | fold 内 LLM 调用 | 全局 TokenMeter（既有） | 既有配额口径 |

## 分布式事务 & 一致性策略

- 无跨服务事务：记忆槽与主信箱同处一个 `Command(update=...)`，由 LangGraph **原子应用**——不存在"主信箱写入而记忆丢失"的中间态；
- Checkpointer 整态持久化/恢复，无独立一致性面；折叠降级丢弃头部为设计内语义（spec 已声明）。

## 限流、熔断、降级（APISIX）
- 不涉及新增（无 HTTP 行为变化）；折叠 LLM 调用受既有配额拦截体系保护。

## 数据迁移 & 灰度策略
- **无迁移**：旧会话缺槽 → init 幂等初始化；
- **rights 灰度**：纯等价重构，权益链路 e2e 输出对照（回复与预约状态机推进一致）为放行门禁；
- **回滚**：整体 revert；回退后旧会话多出的 3 个槽位字段被 Checkpointer 反序列化容忍、无消费者。

## 风险点、降级、回滚方案

> 重点：必须明确回滚路径，上线前确认可回滚

| 风险 | 影响等级 | 降级方案 | 回滚方式 |
| ---- | -------- | -------- | -------- |
| 消费切换致三链路行为劣化（私有视图丢他 Agent 回复上下文） | 中 | 用户消息全量在镜（用户侧信息不丢）；symptom_summary 跨 Agent 传递保留；e2e 三链路回归门禁 | git revert（记忆写入为增量，旧会话容忍） |
| 出口遗漏双写（记忆断层） | 中 | 出口清单（3+3+4=10 个）写入 tasks 逐口核对；测试断言每个出口 update 含槽位 | revert |
| rights 重构引入行为偏差 | 中 | 等价 diff 审查（除四件套替换外零改动）+ 权益 e2e 对照 | 单独 revert rights 提交（独立 commit 隔离） |
| 折叠领域模板质量差（摘要丢关键事实） | 低 | 模板经单测样例校验；降级语义保底（最坏=丢头部，与现状同） | 模板文案迭代（无结构影响） |
| 折叠额外 token 成本 | 低 | 低频（>12 条才触发）+ 计量可见（/user/quota 观察） | 常量调参（后续迭代） |

## 监控、日志、告警
- 结构化日志事件 `private_fold`（agent / 折叠条数 / 是否降级），trace_id 随请求贯穿；
- 折叠 LLM 调用入既有 token 计量（既有 `quota_record_fail` 告警口径）；
- 折叠频次/降级率指标聚合登记 issue，本次仅日志。

## 测试方案
- **单元测试**（TDD 红→绿，`tests/orchestration/`）：
  - `test_memory_private.py`（四件套通用）：init 幂等/缺槽容错；sync 幂等（同批消息按 id 去重、仅取尾部 Human 段）；fold 超限（保尾 8、摘要合并、失败降级丢头+日志）；append_to_mirror / private_messages 构造断言；
  - `test_private_memory_agents.py`（三 Agent 接入）：`set_model` 注入 FakeModel 捕获 ainvoke 输入——断言含私有镜像+摘要背景、**不含其他 Agent 回复**；**10 个 Command 出口** update 均含对应记忆槽；symptom_summary 传递与 education 检索 query 行为不变；
  - rights 等价：`_rights_emit` 产物结构断言（双写 + goto/extra 原样 + 业务字段完整）。
- **节点级两轮模拟**（记忆延续）：`node(state)` → update 合并进 state（模拟 Checkpointer）→ 二次调用 → 断言镜像延续/摘要生效/无重复同步。
- **e2e 回归门禁**（真实环境）：三链路行为对照 + 断点续问脚本（采集→问科普→切回，追问不重复）+ 科普不重复推场景 + rights 前后输出对照；既有 106 项测试保持全绿。

## CR评审检查清单（blocker / 建议项，直接用于PR评审）

🔴 阻断项（不满足不能合并）
- **单一来源**：四件套只允许存在于 `struct/memory.py`，任何 Agent 内复制粘贴实现一律拒绝；
- **消费切换完整性**：symptom/triage/education 三文件内 `*state["messages"]` 直接展开清零（消费一律经 `private_messages`），输入捕获测试锁定；
- **出口双写全覆盖**：10 个 Command 出口逐口核对（含 education 三 handoff、symptom 硬上限、triage 双 P0 分支），漏写即拒；
- **rights 等价纪律**：rights_agent.py 除四件套替换外**零逻辑 diff**（prompt/状态机/answered/appointing 任何变动拆独立变更）；
- **主 prompt 零变更**：SYMPTOM/TRIAGE/EDUCATION 主 prompt 文案不动（仅经 background_block 追加背景段）；`symptom_summary` 机制与 Supervisor 全局折叠零变更；
- **折叠降级语义保留**：失败 WARN 日志 + 丢弃头部保尾 8 条（不得改为保全部或静默吞错）；
- **槽位权限约定**：ConsultState 新槽注释"仅对应 Agent 读写"；supervisor.py 不得引用三个新槽；
- **测试先行**：每任务单元红→绿可追溯；10 出口/输入隔离断言缺一不可。

🟡 优化建议项（不阻塞合并，登记issue后续迭代）
- 记忆折叠频次/降级率指标聚合；
- education 检索 query 结合私有摘要（指代消解）；
- S4 类型化记忆（dict→Pydantic）；
- 窗口/上限常量（15/12/8）可配化与调参。

## 上线步骤
1. 合入前置：单测全绿 + 三链路 e2e 对照通过 + rights 权益链路输出对照一致；
2. 测试环境验证：断点续问 / 不重复推 / 二次分诊三脚本（验收信号）；
3. 生产发布：常规流程（无配置/表变更、无运维窗口依赖）；
4. 观测窗口：关注 `private_fold` 降级率与 `/user/quota` 折叠增量；异常即 revert（旧会话容忍回滚）。

## 方案备注
- 排期：四件套通用化+rights 等价（0.5 天）→ 三 Agent 接入+测试（1~1.5 天）→ e2e 回归（0.5 天），合计约 2~2.5 天；
- 与 prod-arch-refactor 生产化底座无接口/配置/存储耦合，纯编排层内部增强；
- S4（类型化）可将四件套的 dict 载体平滑替换为 Pydantic——本方案函数签名已按"mem 为唯一载体参数"设计。


