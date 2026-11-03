# 开发任务清单

> 变更：`s3-private-memory`（spec: agent-private-memory）
> 基于 Proposal / Spec / Design 评审结论生成；任务粒度=单 PR，小步合并；
> **TDD 强制**：`[测试+实现]` 任务先写失败测试（红）→ 确认失败原因正确 → 最小实现（绿）→ 重构。

## 任务列表

| 序号 | 任务描述 | 关联spec | 优先级 | 预估工时 | 交付物 | 依赖任务 |
| ---- | -------- | -------- | ------ | -------- | ------ | -------- |
| T1 | ✅[测试+实现] 四件套通用化：`struct/memory.py` 新增 `init_private_memory / sync_private_mirror / fold_private_mirror / append_to_mirror / private_messages` + SYMPTOM/EDUCATION/TRIAGE 三份领域折叠模板；红测试 `test_memory_private.py`（init 幂等容错 / sync 按 id 幂等且仅取尾部 Human 段 / fold 保尾8+摘要合并+失败降级丢头 / private_messages 构造） | agent-private-memory | P0 | 4h | memory.py + `tests/orchestration/test_memory_private.py` | — |
| T2 | ✅[实现] `ConsultState` 新增 `symptom_memory / education_memory / triage_memory` 三槽位（dict，注释约定"仅对应 Agent 读写，Supervisor 不消费"） | agent-private-memory | P0 | 0.5h | consult_state.py | — |
| T3 | ✅[测试+实现] rights 等价切换：`_init_mem/_sync_mirror/_fold_mirror` 删除改调通用件、`_rights_emit` 底层 append 换 `append_to_mirror`（**其余零逻辑 diff**）；红测试 `_rights_emit` 产物结构断言（双写+goto/extra 原样+answered/appointing 完整）+ 意图/生成输入构造不变断言 | agent-private-memory | P0 | 2h | rights_agent.py + 单测 | T1 |
| T4 | ✅[测试+实现] symptom 接入：入口四件套（init→sync→fold）→ 追问/硬上限总结/判断器三处输入切 `private_messages` 私有视图 → 3 个 Command 出口（硬上限→supervisor / 追问→`__end__` / 完成→supervisor）双写；红测试：输入捕获（含镜像+摘要背景、不含他 Agent 回复）+ 3 出口 update 含槽位 + 两轮模拟记忆延续 + symptom_summary 产出不变 | agent-private-memory | P1 | 3h | symptom_agent.py + 单测 | T1, T2 |
| T5 | ✅[测试+实现] triage 接入：入口四件套 → 分诊输入切私有视图（TRIAGE_PROMPT + symptom_summary 段 + 私有摘要背景 + 镜像）→ 3 个出口（规则 P0→emergency / LLM P0→emergency / P1~P3→supervisor）双写；红测试：同 T4 口径 + 紧急通道（pre_triage_check 命中）出口亦双写 + 二次分诊摘要可见断言 | agent-private-memory | P1 | 2h | triage_agent.py + 单测 | T1, T2 |
| T6 | ✅[测试+实现] education 接入：入口四件套 → 生成输入切私有视图（检索资料段 + 私有摘要背景 + 镜像；**检索 query 仍取主信箱最后一条用户消息**）→ 4 个出口（未覆盖 handoff / 越界 handoff / 需就医 handoff / 正常→supervisor）双写；红测试：同 T4 口径 + handoff 回复入镜断言 + query 行为不变 | agent-private-memory | P1 | 3h | education_agent.py + 单测 | T1, T2 |
| T7 | ✅[验证] 静态回归门禁：pytest 全绿（106+新增）；`check_layering.py` 通过；grep 核查 ①三 Agent 文件内 `*state["messages"]` 清零 ②`supervisor.py` 零新槽引用 ③主 prompt 文件（prompts/symptom|triage|education.py）零 diff | agent-private-memory | P1 | 1h | 回归记录 | T3~T6 |
| T8 | ✅[验证] e2e 门禁与文档（真实环境）：三链路行为对照 + 断点续问脚本（采集→问科普→切回不重复追问）+ 科普不重复推场景 + rights 权益链路前后输出对照；README §9 与 ARCHITECTURE §8.3 演进状态更新 | agent-private-memory | P2 | 3h | e2e 记录 + 文档更新 | T7 |

### 任务细分说明

> 每个任务单元严格按 **红（写失败测试并确认失败原因正确）→ 绿（最小实现）→ 重构** 推进。

- 任务T1（四件套）：红——五函数均不存在（ImportError/AttributeError）；绿——从 rights `_init_mem/_sync_mirror/_fold_mirror` 平移并参数化（fold_prompt/agent_name 入参，logger 按 `yibot.memory.<agent>` 命名，降级 WARN 含 `event="private_fold"`）；领域模板按 design §架构设计侧重（症状细节与进度 / 已推主题与偏好 / 分诊结论与依据，≤300 字，复用 FOLD_PROMPT 骨架改侧重行）。
- 任务T3（rights 等价）：红——断言 `_rights_emit` 产物结构与既有行为完全一致（含业务字段）；绿——替换调用后**diff 审查仅限四件套替换**（CR 红线）；rights 折叠继续传 FOLD_PROMPT（行为不变）。
- 任务T4~T6（三 Agent）：统一模式——节点入口 `mem = sync(init(state, "<slot>"), state)` → `await fold_private_mirror(mem, model, <领域模板>, "<agent>")` → 消费 `private_messages(...)` → 每出口 `append_to_mirror(mem, ai_msg)` 并在 update 中携带槽位；红测试用 `set_model` 注入 FakeModel（捕获 ainvoke 输入、按 prompt 前缀返回对应结构化/文本响应）；两轮模拟=将首轮 update 合并进 state 再调 node。
- 任务T7（静态门禁）：三条 grep 即 CR 阻断项的机械化复查，结果写入交付物。
- 任务T8（e2e）：断点续问脚本以同一会话连续三次 `/chat/agent`（症状问题→科普问题→继续症状描述）实现，人工核对追问不重复；rights 对照使用改造前后同输入输出比对。

## 单元测试要求

- 必须覆盖的场景：正向（四件套/接入/双写/两轮延续）、分支（空记忆首问、断点续问摘要生效、handoff 入镜、紧急通道出口）、异常（折叠失败降级丢头+日志、记忆槽缺字段容错、判断器异常 fallback 路径不破坏双写）、幂等（sync 同批去重、多轮模拟不重复入镜）、边界（镜像恰好 12 条不折叠、13 条触发保尾 8）；
- Mock 依赖方式：模型一律 `set_model` 注入 FakeModel（捕获输入/可编程输出/可注入失败）；不触碰真实 LLM/MCP/Redis；HTTP 层不涉及（纯编排层变更）；
- 每个任务勾选前必须附测试运行输出（红→绿各一次）。

## 预检查清单（提CR前自检）

- [ ] 单元测试补充完成（红→绿记录可追溯）
- [ ] CR 阻断清单（design §CR评审检查清单）逐项自查：四件套单一来源 / 三文件 `*state["messages"]` 清零 / 10 出口双写 / rights 零逻辑 diff / 主 prompt 零变更 / 折叠降级语义 / 槽位权限 / 测试先行
- [ ] pytest 全绿（106+新增）；`check_layering.py` 通过
- [ ] 折叠日志含 `event="private_fold"` 与 trace_id；无 print 新增
- [ ] supervisor.py / prompts 主文件 / symptom_summary 机制零 diff（grep 核查记录）

## 上线准备清单

- [ ] 三链路 e2e 对照通过（问诊/科普/权益行为不劣化）
- [ ] rights 权益链路改造前后输出对照一致（放行门禁）
- [ ] 断点续问 / 科普不重复推 / 二次分诊三场景脚本验收（spec 验收信号）
- [ ] 回滚预案确认：revert 后旧会话容忍（已验证 Checkpointer 对多余槽位无消费者）
- [ ] 观测项就绪：`private_fold` 日志关键字订阅；/user/quota 折叠增量观察窗口

## 任务备注

- **提交隔离**：T3（rights 等价）独立 commit，便于单独 revert（design 风险表）；T4/T5/T6 各自独立 commit；
- **顺序约束**：T1/T2 先行（四件套+槽位）；T3 与 T4~T6 可并行开发但合入顺序 T3 先（等价基线确立后再动三 Agent）；
- **不触碰**：supervisor.py、struct/schemas.py、prompts 主文案、api 层、data 层（本变更纯 orchestration 内部）；
- **登记 issue（不阻塞）**：折叠指标聚合、education 检索指代消解、S4 类型化、常量可配化；
- 排期对照 design §方案备注：T1~T3 约 0.5~1 天，T4~T6 约 1~1.5 天，T7~T8 约 0.5 天。
