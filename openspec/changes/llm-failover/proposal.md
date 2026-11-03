# 提案：LLM 模型侧降级与多模型容灾（llm-failover）

> 方案依据：[`docs/模型降级容灾技改.md`](../../../docs/模型降级容灾技改.md)（v1.0 定稿）；
> 本变更范围 = 方案 **L1 + L2**（L3 分级降级架构按方案 §7 另立变更）。

## 背景动因

1. **已发生的事故（最直接动机）**：2026-11-02 T24 e2e 回归中，`.env` 模型快照 `qwen-plus-2025-07-28` 在 DashScope 侧下线，全部 LLM 调用返回 `404 Model not exist`，**问诊/科普/权益三链路全站 50000**，靠人工换模型别名才恢复（技改.md §9.5）——单模型配置 = 全站单点，且"模型下线"类故障不可靠重试恢复。
2. **重试策略不分类**：`ChatOpenAI(max_retries=2)` 对 404/鉴权失效/余额耗尽等**不可重试故障**仍盲目重试，最坏 `timeout 60s × 3 次尝试 = 3 分钟`挂起（网关 60s 先 504）。
3. **无模型级熔断**：工具层（MCP）已有进程级三态熔断 + LB + 换实例重试，而影响面更大的模型层是裸的——故障期间每个请求都打满重试+超时，故障被放大而非隔离。
4. **无降级链**：主模型故障即异常上抛全局兜底 50000，没有"主→备（跨厂商）"的层级逃生。
5. **为什么是现在**：医疗问诊业务即将生产放量；厂商侧模型快照下线属常态事件（本次实证），每次事故需人工介入恢复不可接受；备选厂商凭据已具备（.env 现存智谱 GLM + DashScope 两组真实 Key）。

## 当前现状

- **模型工厂单点**：`model/provider.py` 的 `chat_model()` 唯一读 `GLM_BASE_URL/GLM_MODEL_ID/GLM_API_KEY`（当前指向 DashScope `qwen3.8-flash`），温度/超时/重试可配但仅单 provider；全局挂 TokenMeter 回调。
- **懒代理挂载点已就绪**：`orchestration/model_provider.py` 的 `_LazyModelProxy` 拦截全部属性访问、`set_model` 可注入——**熔断切换可在此层实施，全部 Agent 零改动**（prod-arch-refactor T19 消除模块级单例的设计红利）。
- **结构化输出依赖面**：全项目 8+ 处决策点（supervisor 路由 / symptom 判断 / triage / education 分组+生成 / rights 意图+抽槽+匹配 / 记忆折叠）全部经 `with_structured_output`——**备选模型的结构化兼容是准入硬门槛**；LangChain `with_fallbacks` 与 `with_structured_output` 组合存在 API 坑（fallback 包装后无 structured 方法），需封装。
- **熔断参照实现**：`tools/mcp_gateway/instance_registry.py` 已有 closed→open→half_open 三态熔断（连续失败阈值/冷却/半开探测恢复），语义可直接移植。
- **配置基建**：`config/settings.py`（pydantic-settings）集中 30+ 环境变量，候选链配置零障碍；结构化日志体系（`core/logging.py`，trace_id 贯穿）可承载 failover 指标事件。
- **可观测缺口**：模型调用失败只散在 langchain 异常栈，无 failover 次数 / 当前主模型 / 熔断状态口径。

## 目标与非目标

✅ 本次目标（可验证、本次必须落地；对应方案 G1~G5 在 L1+L2 的子集）

- G1【故障分类】LLM 调用异常三分（可重试 / 可切换 / 业务错误）：可重试交原生重试，可切换立即计熔断，业务错误原样上抛——不可重试故障零无效重试；
- G2【多 Provider 容灾】主模型故障（下线 404 / 鉴权 401 / 余额 403）自动切换备选 Provider（跨厂商），三链路行为不中断；
- G3【模型级熔断】连续可切换故障达阈值 → 熔断当前主（后续请求不再打它），冷却期满半开探测恢复——与 MCP 网关对等的三态语义；**状态经 Redis 跨实例共享（多实例部署全实例一致熔断/切换）**，Redis 不可达时降级进程内状态保底可用；
- G4【请求级降级链】单请求内主→备逐级尝试（不等熔断窗口），**结构化调用点全覆盖**（8+ 处 `with_structured_output` 全部获得降级能力）；
- G5【准入与可观测】启动探活 + 结构化冒烟把关候选准入；`llm_failover / llm_circuit_open / llm_probe_result` 结构化日志 + 管理端点可查当前主/候选健康/熔断状态。

❌ 非目标（明确本次不做，控制范围蔓延，后续迭代）

- **L3 分级降级架构**（小模型分工：路由/折叠走专用小模型；规则兜底话术：模型全挂时 P0 红旗正则层独立出急救指引）——按方案 §3.3 另立 OPSX 变更；
- tenacity 指数退避（原生 max_retries 已覆盖可重试类；L3 一并收敛）；
- 按 Provider 维度的配额统计（登记 issue）；
- LLM 响应质量对比/自动择优（failover 只管可用性不管质量）；
- 网关侧任何变更（LLM 为后端出站调用，不经 APISIX）。

## 能力清单

### 新增能力

- `llm-failover`：LLM 故障切换与降级——故障三分类、候选 Provider 链（跨厂商）、模型级三态熔断、请求级降级（含结构化调用兼容）、候选准入探活、failover 全量可观测。

### 修改已有能力（无则删除本段）

- （主规格库现有能力 `agent-private-memory` 不受影响——记忆折叠调用经懒代理自动获得容灾，无行为变更。）

## 纳入范围 / 排除范围

### 纳入范围

- `core/` 新增 LLM 故障分类器（RETRYABLE / SWITCHABLE / FATAL_BIZ 三类判定）；
- `config/settings.py`：候选 Provider 链配置（`LLM_PROVIDERS` 有序列表 + 每候选 base_url/api_key/model/timeout）+ `LLM_FAILOVER_ENABLED` / `LLM_CIRCUIT_FAIL_THRESHOLD` / `LLM_CIRCUIT_COOLDOWN`；
- `model/provider.py`：多候选构造（各候选独立挂 TokenMeter 回调，计量随切换自动跟随）；
- `model/failover.py`：多候选构造 + **熔断注册表（Redis 共享态 + 进程内降级兜底）**；
- `orchestration/model_provider.py`：代理层故障捕获分类 + 当次降级重试 + 熔断计数上报（三态处置收敛于代理）；
- 请求级 fallback 的**结构化兼容封装**（各候选先 `.with_structured_output(schema)` 再组降级链）；
- lifespan 启动探活 + 结构化冒烟（失败候选不进链并告警）；
- 管理端点：当前主模型 / 候选健康 / 熔断状态（鉴权同 `/user/quota`）；
- 观察模式：`LLM_FAILOVER_ENABLED=false` 时仅记 `would_failover` 日志不实际切换（灰度/回滚通道）；
- `.env.example` 模板更新；
- 单元/集成测试（故障分类矩阵、三态迁移、切换后 Agent 生效）+ e2e 故障演练（改错模型名模拟下线）。

### 排除范围

- L3 全部内容（见"非目标"）；
- 依赖方向/分层结构调整（分类器落 core、构造落 model，check_layering 不变）；
- 前端 Chatte 任何改动；
- 现有 8+ 结构化调用点的业务代码改动（代理层统一封装，Agent 零改动）。

## 依赖项

- **备选厂商凭据（已具备）**：.env 现存智谱 GLM + DashScope 两组真实 Key，无需新申请；
- 上游基建全部就绪：懒代理挂载点、MCP 网关三态熔断参照实现、结构化日志体系、Settings 集中配置；
- 无表结构 / Redis / 外部服务变更；无前端配合。

## 待确认问题

1. ~~**备选厂商与模型选型**~~ **✅ 已确认（2026-11-03 评审）**：第一备选 = **智谱 GLM**（`https://open.bigmodel.cn/api/paas/v4` + `glm-4-flash`；Key 复用 .env 既有 GLM_API_KEY，候选链使用新独立变量名 `LLM_PROVIDER_GLM_*`，与现 DashScope 占用的 `GLM_*` 命名解耦）。
2. **候选结构化兼容把关方式**：探活冒烟自动判（L2 内置）vs 首期人工预验证准入清单（建议两者兼用：探活为准，人工清单作为首期参考）。
3. **管理端点形态**：`GET /user/llm-status`（挂既有鉴权）返回 JSON 状态——是否需要接入告警通道（本期仅结构化日志订阅，告警系统接入登记 issue）。

## 初步风险预判

- **备选模型结构化输出不兼容**（最高风险）：幻觉格式/不支持 function calling → 探活冒烟准入 + fallback 链内结构化失败降级文本重试一次；
- **熔断误切**：瞬时 429 被误判可切换 → 分类器仅对 404/401/403 等确定性状态码熔断，429 永远走原生重试；
- **代理层异常捕获破坏原语义**：仅拦截分类表内异常类型，其余原样穿透；特征测试锁定；
- **备选厂商延迟/成本差异**：候选带独立 timeout；切换事件告警提示成本口径变化；
- **回滚**：`LLM_FAILOVER_ENABLED=false` 一键回单 Provider 现状行为（配置级回滚，无代码回滚依赖）。

## 验收信号

- **故障切换**：主 Provider mock 恒 404 → 3 请求熔断 → 后续请求自动走备选实例，Agent 零改动全部生效；
- **真实演练**：把主模型名改错模拟下线 → 三链路（问诊/科普/权益）仍 200 且回复正常；恢复主模型名 → 冷却期满半开探测回归主；
- **分类正确性**：404/401/403 → 切换计熔断；429/5xx/超时 → 原生重试不熔断；上下文超限 → 原样上抛；
- **准入把关**：探活失败的候选不进链且有 `llm_probe_result` 告警日志；
- **可观测**：`llm_failover`/`llm_circuit_open` 事件日志含 trace_id；管理端点可查当前主/候选健康/熔断状态；
- **回滚**：`LLM_FAILOVER_ENABLED=false` 后行为与现状完全一致；
- **质量门**：pytest 全绿（现有 147 项不回退 + 新增分类矩阵/三态迁移/切换生效测试）；`check_layering.py` 通过。
