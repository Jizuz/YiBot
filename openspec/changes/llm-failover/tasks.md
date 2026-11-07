# 开发任务清单

> 变更：`llm-failover`（spec: llm-failover；2026-11-03 评审修订：熔断态 Redis 共享、全设计多实例化）
> 基于 Proposal / Spec / Design 评审结论生成；任务粒度=单 PR，小步合并；
> **TDD 强制**：`[测试+实现]` 任务先写失败测试（红）→ 确认失败原因正确 → 最小实现（绿）→ 重构。

## 任务列表

| 序号 | 任务描述 | 关联spec | 优先级 | 预估工时 | 交付物 | 依赖任务 |
| ---- | -------- | -------- | ------ | -------- | ------ | -------- |
| T1 | ✅[测试+实现] 故障分类器 `core/llm_errors.py`：`classify(exc)` 封闭三分类（RETRYABLE/SWITCHABLE/FATAL_BIZ）；红测试分类矩阵（openai 各异常类×status_code×langchain 包装层×上下文超限×未知→RETRYABLE） | llm-failover | P0 | 3h | core/llm_errors.py + `tests/core/test_llm_errors.py` | — |
| T2 | ✅[测试+实现] 候选链配置与构造：Settings 增 `LLM_PROVIDERS`(JSON 数组→`ProviderConfig` 列表)/`LLM_FAILOVER_ENABLED`/阈值/冷却；`model/provider.py` 增 `build_candidate_model(cfg)`（各候选挂 TokenMeter）；未配置回退 GLM_* 单候选（现状行为对照测试） | llm-failover | P0 | 2h | settings+provider + `tests/model/test_provider_chain.py` | — |
| T3 | ✅[测试+实现] 共享熔断注册表 `model/failover.py`：Redis 三键（state hash/fail INCR/probe NX 锁，全带 TTL）；三态迁移/healthy_chain 按配置序推导（无集中主指针）/report_failure(SWITCHABLE 计、成功 DEL 重置)/snapshot 无密钥；**Redis 不可达降级进程内镜像兜底**；红测试（fakeredis）：三态迁移/跨实例计数±1/双 registry 同库探测单飞/降级兜底/键 TTL 断言 | llm-failover | P0 | 4h | model/failover.py + `tests/model/test_failover_registry.py` | T2 |
| T4 | ✅[测试+实现] 代理包装增强 `orchestration/model_provider.py`：`__getattr__` 对 callable 通用包装（同步/异步）；SWITCHABLE→上报+**当次换下一健康候选重试一次**（逐级不循环）；RETRYABLE/FATAL 穿透；`with_structured_output` 特判（→T5）；`set_model` mock 直通与 `chat_model()` 契约**特征测试锁定**（现状语义零变化）；观察模式仅记 `would_failover` | llm-failover | P1 | 3h | model_provider + `tests/orchestration/test_proxy_failover.py` | T1, T3 |
| T5 | ✅[测试+实现] 结构化降级 `model/fallback_wrapper.py`：`StructuredFallbackRunnable(schema, registry)`——healthy_chain 逐候选 `with_structured_output` try→结构化失败同候选纯文本一次→下一候选；链尽上抛末级 | llm-failover | P1 | 2h | fallback_wrapper + `tests/model/test_fallback_wrapper.py` | T3 |
| T6 | ✅[测试+实现] 探活 `model/probe.py`：`probe_all`（文本 ainvoke+structured 冒烟，失败候选剔除+`llm_provider_unhealthy`）；后台探测协程（open 候选冷却期满→抢 NX 锁单次探测→回写共享态；lifespan 对称启停）；红测试：准入剔除/NX 单飞（双实例同库仅一方探测）/探测异常只记日志 | llm-failover | P1 | 2h | model/probe.py + `tests/model/test_probe.py` | T3 |
| T7 | ✅[测试+实现] 管理端点与装配：`GET /user/llm-status`（挂 get_current_user，读 snapshot 无密钥，统一响应）；main.py lifespan 装配（probe_all+start/stop_probe_worker）；`.env.example` 候选链示例（含智谱 GLM 备选） | llm-failover | P1 | 1.5h | api/routes/llm_status.py + 装配 + 端点测试 | T3, T6 |
| T8 | ✅[验证] 集成测试：单实例链（FakeModel 主恒 404→3 请求熔断→走备→冷却期满→探测回切）；**多实例链**（双 registry 共享 fakeredis→实例 A 熔断后 B 立即同视图不打主） | llm-failover | P1 | 1.5h | `tests/model/test_failover_integration.py` | T4~T6 |
| T9 | ✅[验证] 静态门禁：pytest 全绿（147+新增）；`check_layering.py`；三条 grep——①`orchestration/sub_agent/*` 与 `supervisor.py` 零 diff ②8+ 结构化调用点调用方式不变 ③全库密钥零出现（api_key 不落日志/端点/快照） | llm-failover | P1 | 1h | 门禁记录 | T1~T8 |
| T10 | ✅[验证] e2e 故障演练（真实环境）：主模型名改错（模拟下线）→三链路 200→恢复名→探测回切；`LLM_FAILOVER_ENABLED=false` 全程行为现状对照；DRILL 式记录 + `docs/模型降级容灾技改.md` 回写实施差异 | llm-failover | P2 | 3h | 演练记录 + 文档回写 | T9 |

### 任务细分说明

> 每个任务单元严格按 **红（写失败测试并确认失败原因正确）→ 绿（最小实现）→ 重构** 推进。

- 任务T1：双层映射——先判 langchain_openai 包装异常（其 `__cause__`/`status_code`），再判 openai 原生类型，最后 status_code 兜底；分类表模块级常量化（CR 红线：表外无散落判断）；**429/未知恒 RETRYABLE** 由测试显式锁定。
- 任务T3：键命名严格 `llm:fo:*`；state 键 TTL=冷却×2（防孤儿永久熔断）；计数键成功 DEL（连续语义）；降级兜底以注入 failing redis 客户端模拟（抛 ConnectionError）断言进程内镜像接管 + `llm_fo_redis_degraded` 事件。
- 任务T4：包装函数对**全部 callable 通用包裹**（非白名单，覆盖 stream/批量）；每候选重试一次语义=healthy_chain 顺序取下一个（不回头）；特征测试组=改造前行为的快照（mock 直通/异常原样/属性转发）。
- 任务T6：探测调用经候选实例（计量自动入账）；探测结果回写共享态供他实例读取；worker 异常只记日志不退出。
- 任务T7：端点响应 `{enabled, current, providers:[{name,state,consecutive_failures,model}]}`——**显式断言无 api_key 字段**。
- 任务T10：演练步骤写入交付物（含回切时间线）；观察模式对照=开关 false 下同请求序列响应与主干分支逐项一致。

## 单元测试要求

- 必须覆盖：正向（分类/构造/三态/切换/结构化降级/探活准入/端点）；分支（请求级降级先于熔断、文本重试一次、观察模式、回退单候选）；异常（Redis 不可达降级、探测异常、链尽上抛、langchain 包装层）；幂等（计数 DEL 重置、探测 NX 单飞、包装层重复属性访问）；边界（计数恰好达阈值、冷却期满瞬时、±1 并发近似、键 TTL 过期自愈）；
- Mock 依赖：Redis 一律 fakeredis（多实例=两个 registry 共享同一 fakeredis 实例）；模型经 `set_model`/FakeModel（可编程异常：按调用次数抛 NotFound/RateLimit/超时）；探活/mock 注入不触真实网络；
- 每任务勾选前附红→绿运行输出。

## 预检查清单（提CR前自检）

- [ ] 单元测试补充完成（红→绿记录可追溯）
- [ ] CR 阻断清单逐项自查：零改动红线（sub_agent/supervisor 零 diff）/ 分类表封闭（429·未知恒 RETRYABLE）/ 计量跟随（各候选挂 TokenMeter）/ 密钥红线（日志·端点·快照零泄漏）/ 熔断语义（不计数类·成功重置·open 不接流量·探测 NX 单飞·**Redis 键全带 TTL**）/ 兼容不变量（chat_model·set_model 特征锁定·未配置=现状）/ 开关对称 / 测试先行
- [ ] pytest 全绿；`check_layering.py` 通过
- [ ] 事件日志齐全：`llm_failover/llm_circuit_open/llm_circuit_close/llm_probe_result/llm_provider_unhealthy/would_failover/llm_fo_redis_degraded`
- [ ] `.env.example` 与 Settings 字段一致

## 上线准备清单

- [ ] 集成双链（单实例切换回切/多实例共享视图）通过
- [ ] 默认 `LLM_FAILOVER_ENABLED=false` 发布；启动探活事件核对候选准入（智谱 GLM 结构化冒烟通过）
- [ ] 观察期 ≥3 天：`would_failover` 量与误判率核对（重点 429 无误报）
- [ ] 开启切换：多实例逐台滚动（Redis 共享态保证一致）；`/user/llm-status` 与三告警关键字订阅就绪
- [ ] e2e 故障演练记录归档（DRILL 式）
- [ ] 回滚预案确认：开关 false（秒级）→ revert（兼容回退兜底）

## 任务备注

- **提交隔离**：T4（代理包装）独立 commit（高危变更可单独 revert）；T3/T6（共享态与探测）独立 commit；
- **顺序约束**：T1~T3 先行（分类/配置/注册表）；T4 依赖 T1+T3；T5/T6 依赖 T3 可并行；T8 汇总；
- **范围外登记**：去除 Chroma 本地 RAG 降级（评审反馈②）**另立变更 `remove-local-rag`**（待用户发起，不属本变更）；多实例共享态已按评审反馈①并入；
- **登记 issue（不阻塞）**：按厂商配额统计与成本报表、tenacity 收敛（L3）、告警系统接入、主动健康巡检；
- 排期对照 design §方案备注：L1（T1~T4）~2 天 → L2（T5~T8）~2 天 → 演练观察（T9~T10 + 3 天观察期）。
