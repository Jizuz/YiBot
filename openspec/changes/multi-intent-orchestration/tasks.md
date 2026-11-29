# 开发任务清单

> 基于 multi-intent-orchestration 的 Proposal / Spec / Design 评审结论生成（两项决策已闭环：急症清队整体丢弃、新建 tool_agent 轻量节点）。
> **TDD 强制纪律**：每个实现类任务先写失败测试并确认失败原因正确（实现不存在），再最小实现转绿，再重构；任务完成即勾选。

## 任务列表

| 序号 | 任务描述 | 关联spec | 优先级 | 预估工时 | 交付物 | 依赖任务 |
| ---- | -------- | -------- | ------ | -------- | ------ | -------- |
| 1 ✅ | `arbitrate` 仲裁纯函数（测试先行→实现）：白名单剔除（防注入）/急症清队（打断 appointing 且整体丢弃不留残队）/流程锁定（appointing 中 rights 锁队首）/优先级排序/同 kind 合并/空输入/超 5 截断 | multi-intent-orchestration | P0 | 1d | 纯函数 + 单测（全场景与边界） | — |
| 2 ✅ | `MultiIntentDecision`/`IntentItem` schema 与拆解调用封装（测试先行→实现）：结构化输出契约/解析异常与超时退化单意图/`SupervisorDecision` 保留不动 | multi-intent-orchestration | P0 | 0.5d | schema + 拆解封装 + 单测（Mock 模型） | — |
| 3 ✅ | `supervisor_node` 队列化改造（测试先行→实现）：`ConsultState` 增 `intent_queue`/`intent_total`；新输入拆解+仲裁+出队路由；无新输入仅消化（**拆解调用次数 0 断言**）；队列空收尾；`MULTI_INTENT_ENABLED=false` 走原 route 单选分支；硬路由三段原样回归 | multi-intent-orchestration | P0 | 1.5d | 节点改造 + settings 开关 + 单测 | 1,2 |
| 4 ✅ | `tool_agent` 轻量节点（测试先行→实现）：只读意图路由至此；parallel tool_calls 并发执行（白名单工具）；单工具失败容错不阻断；**零记忆槽写入断言**；`KIND_TO_AGENT` 映射 | multi-intent-orchestration | P0 | 1d | 新节点 + 单测 | 2 |
| 5 ✅ | SUPERVISOR_PROMPT 重写（单选路由→意图拆解指令，集中管理版本化）+ `final_response` 分段聚合 + 队列预告模板 + `/chat/agent` 响应追加 `pending_intents` | multi-intent-orchestration | P0 | 1d | prompt + 聚合出口 + 单测 | 3 |
| 6 ✅ | e2e 集成用例（fakeredis + Mock 模型 + 桩网关通道）：单句三意图全消化分段回复；appointing 插急症打断（原队列不再消化断言）；注入伪造 kind 剔除；旧会话（无队列字段）恢复；"然后呢"续问消化存量 | multi-intent-orchestration | P0 | 1d | e2e 用例 | 3,4,5 |
| 7 ✅ | 全量回归收口：pytest 全绿（267 基线 + 新增）+ check_layering + design §CR 阻断清单 11 项逐项自检 | 全部 | P0 | 0.5d | 回归记录 + 自检勾验 | 6 |

### 任务细分说明

- 任务1（arbitrate，TDD）：
  - 要点：纯函数（无 IO/无全局态，入参 `intents + state`）；急症清队=**整队替换写**（返回新队列，原队不残留）；流程锁定的顺延语义（rights 锁队首、其余保持 priority 序）；超 5 截断在仲裁末段（截断项计数告警日志）
  - 自测要点：空输入返回空队；全剔除返回空队（收尾语义由任务 3 消费）；appointing + 急症组合 = 清队插顶
- 任务2（schema/拆解封装，TDD）：
  - 要点：`kind` Literal 白名单含 `other`（拆解域外意图落 other，仲裁剔除）；拆解封装捕获超时/解析异常 → 退化单意图（整句 + 兜底 kind 判定）；`emergency` 默认 false
  - 自测要点：Mock 模型返回合法/畸形/超时三类；退化路径行为等价单选
- 任务3（supervisor_node，TDD）：
  - 要点：硬路由三段在队列逻辑**之前**原样保留（原测试不改断言）；新输入判定复用守卫同源逻辑；出队写于 `Command.update`（原子合并）；`MULTI_INTENT_ENABLED` 加 `config/settings.py`（默认 true）
  - 自测要点：拆解调用次数 0 断言（无新输入）；开关 false 走 `SupervisorDecision.route` 原分支；旧 state（无 intent_queue）`or []`
- 任务4（tool_agent，TDD）：
  - 要点：节点输入取队首意图原文（weather kind）；绑定工具白名单（queryWeather/get_nearby_stores）后单次模型调用产出 parallel tool_calls；结果汇总为一条 AIMessage 回 supervisor；不写任何 `*_memory` 槽
  - 自测要点：state diff 断言零记忆槽写入；单工具 mock 失败时其余结果正常
- 任务5（prompt/聚合出口）：
  - 要点：SUPERVISOR_PROMPT 拆解指令（白名单枚举+优先级语义+急症标记+不得编造意图）；final_response 分段模板（【症状】【权益】【天气】…）+ 队列非空预告；`pending_intents` 仅 `/chat/agent` JSON 追加（SSE 端点不动）
  - 自测要点：分段包含各意图标记；预告仅在队列非空出现
- 任务6（e2e）：对齐 spec 验收用例编号可追溯；急症打断用例断言"打断后原队列不再消化"（清队语义）
- 任务7（收口）：`grep -c` 新增测试文件计数；CR 阻断清单逐项在 PR 描述中勾验

## 单元测试要求

- 必须覆盖的场景：正向（拆解→仲裁→路由→消化→聚合全链）、分支（硬路由优先/流程锁定/无新输入/同轮并行工具/旧会话）、异常（拆解失败退化/注入剔除/单工具失败/开关回退等价）、幂等（出队一次消费/重放不二消）、边界（空输入/单意图/全剔除/超 5 截断）
- Mock 依赖方式：模型 Mock（`set_model`/monkeypatch `with_structured_output` 返回）+ fakeredis + MCP 网关通道桩（复用 `tests/tools/test_gateway_channel.py` 的 MockTransport 手法）；沿用项目纯 Mock 风格

## 预检查清单（提CR前自检）

- [ ] CI/测试全绿：pytest 全量（267 基线 + 新增）+ check_layering
- [ ] 单元测试补充完成（每个实现任务红→绿可追溯）
- [ ] 日志、埋点补齐（arbitrate_result/intent_decompose/intent_consumed/降级事件）
- [ ] design §CR 阻断清单 11 项逐项自检通过
- [ ] 无配置遗漏（MULTI_INTENT_ENABLED 入 settings + .env.example 模板）

## 上线准备清单

- [ ] 配置变更提交（开关默认 true；.env.example 模板行）
- [ ] 回滚预案确认（开关回退免发版路径演练：置 false 后原行为等价用例通过）
- [ ] 观测就绪（拆解降级率/漏消化差值/arbitrate 分布事件可查）
- [ ] 测试回归完成（e2e 全部场景记录）

## 任务备注

- 并行排期：任务 1 ∥ 任务 2 可同时启动；任务 3 依赖两者契约冻结；任务 4 与任务 3 可流水；任务 6-7 串行收口；
- 每任务单 PR（粒度已按此拆分），PR 描述关联任务号与 spec 验收用例编号；
- 编排层内聚：不动子 Agent/鉴权/网关/MCP 通道，check_layering 应零新违规。
