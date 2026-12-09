# YiBot — LangGraph 多 Agent 医疗问诊平台

> **编排智能 × 生产级底座 × 统一网关协同**的多 Agent 医疗问诊平台：
> 多意图队列编排 · 硬路由保证 · 双层安全 · 分层记忆 · 跨请求预约状态机 · LLM 多模型容灾 · MCP 工具经统一网关行级权限收口 · OpenAI 兼容流式对话 · 双源身份复核 · LLM Token 配额 · 全链路可观测 · **TDD 319 测试全绿**

## 1. 系统架构

### 1.1 整体拓扑（DubheHub 统一网关协同）

```mermaid
flowchart TB
    FE["Chatte 前端 :5173<br/>(React 19 · 独立仓库 · authFetch 单飞续期)"]

    subgraph GW["DubheHub 统一网关 :19080 (唯一入口)"]
        GW1["/agent/v1/chat/completions<br/>sse 模式: 心跳 / 双通道取消 / 零改写透传"]
        GW2["/user/* /chat/*<br/>auth 模式: 验签 → Redis 限流 → 剥伪造头 → 注入身份头"]
        GW3["/oauth/* /portal/*<br/>直通限流 → user-center (登录/续期/登出)"]
        GW4["/agent/v1/mcp/yibot-tools<br/>mcp 模式: Scope L1/L2 行级权限 → 凭证即焚"]
    end

    subgraph YB["YiBot :8000 (本仓库)"]
        API["api/ 接入层<br/>openai_compat (SSE + 幂等取消) · deps/auth (双源身份)<br/>gateway_context (OBO 捕获) · TraceId · AccessLog"]
        ORC["orchestration/ 编排层<br/>supervisor (多意图队列 + 硬路由) · sub_agent×5 + tool_agent<br/>struct (分层记忆 + 10 Schema) · prompts (集中管理)"]
        MDL["model/ 模型层 + tools/ 工具层<br/>failover (候选链 + 熔断) · probe (探活) · token_meter (全局计量)<br/>mcp_gateway (网关通道 / 能力集市 / OBO)"]
        DAT["data/ 数据层<br/>mysql (Checkpointer) · redis"]
        API --> ORC
        ORC --> MDL
        ORC --> DAT
        MDL --> DAT
    end

    CTRL["DubheHub 控制面<br/>agent-token 签发 · 能力集市 · 计量上报"]
    MCPS["mcp-servers :8090 (Java SpringAI)<br/>6 个 MCP 工具 · KB 检索后端 = HolaRAG"]

    FE -->|"Bearer access (HS256·K, sub+scopes, YiBot 签发)"| GW
    GW -->|"Authorization 原样透传"| API
    GW4 -->|"Nacos discovery"| MCPS
    MDL -->|"agent-token + OBO 用户令牌"| GW4
    MDL -.->|"计量上报 (可选 · 失败不阻断)"| CTRL
```

**YiBot 在网关架构中的双重角色**：

- **业务 Agent**：MCP 工具调用全部经网关——鉴权 / Scope 行级权限 / 熔断限流由网关承担，服务发现与负载均衡下沉 APISIX（Nacos discovery），YiBot 侧不留双轨实现；
- **身份域已剥离（2026-12 技改）**：登录 / 续期 / 登出 / 封号语义**整体迁至 user-center**（平台唯一 OpenID Provider）。本仓不再持有任何签发密钥，只做**复核**：RS256 公钥验签 + jti 黑名单吊销复核（`auth:deny:{jti}`，键名零改动）。网关验签面同步切 RS256 / JWKS（公钥来自 `/oauth/**` 与 `/.well-known/jwks.json`）。

### 1.2 四层分层与依赖方向

| 层 | 目录 | 职责 |
|---|---|---|
| 接入层 | `api/` | 路由×6 · OpenAI 兼容 SSE · 双源身份复核鉴权 · OBO 捕获 / TraceId / 访问日志中间件 |
| 编排层 | `orchestration/` | Supervisor 多意图队列 + 硬路由四段 · 5 个业务子 Agent + tool_agent · 分层记忆 · 10 个 Pydantic 决策 Schema · Prompt 集中管理 |
| 模型层 | `model/` | LLM 供给懒代理 · 多 Provider 候选链容灾（故障分类 / 共享熔断 / 探活 / 结构化降级）· 全局 Token 计量 |
| 工具层 | `tools/` | MCP 网关通道（JSON-RPC 组包 / OBO / 能力集市 TTL 发现 / 错误码话术映射） |
| 数据层 | `data/` | MySQL（业务表 + LangGraph Checkpointer）· Redis（会话 / 令牌 / 配额计数） |

依赖方向**单向**：`api → orchestration → model/tools → data`，由 `scripts/check_layering.py` 静态强制（零违规）。
中间件栈（外→内）：`GatewayContext (OBO 捕获) → TraceId (生成 trace_id) → AccessLog (入口日志)`。

### 1.3 运行时生命周期（`main.py` lifespan）

启动按序：MySQL Checkpointer → `build_graph` → Redis → Token 计量常驻 worker → LLM 候选探活（准入 + 后台半开探测协程）→ MCP 网关预热（失败不阻塞启动）；关闭时逆序优雅退出。

## 2. 核心流程

### 2.1 多 Agent 编排图（LangGraph StateGraph，8 节点）

```mermaid
flowchart TD
    S([用户消息]) --> SUP
    SUP["supervisor<br/>① 全局记忆折叠<br/>② P0 红旗前置<br/>③ 硬路由四段<br/>④ 意图拆解 / 仲裁 / 出队"]
    SUP -->|"need_emergency 已置位"| EMG["emergency_response<br/>急救话术终点"]
    SUP -->|"红旗正则命中 P0<br/>(清队 · 可打断 appointing)"| TRI
    SUP -->|"pending_symptom_collect<br/>(科普越界 → 采集)"| SYM
    SUP -->|"pending_triage<br/>(采集完成 → 分诊)"| TRI
    SUP -->|"rights_memory.appointing<br/>(流程锁定)"| RIG
    SUP -->|"队首 kind: symptom"| SYM
    SUP -->|"队首 kind: triage"| TRI
    SUP -->|"队首 kind: education"| EDU
    SUP -->|"队首 kind: rights"| RIG
    SUP -->|"队首 kind: weather"| TOOL
    SUP -->|"队首 kind: chat / 队列空"| FIN
    SYM["symptom_agent<br/>5 维结构化追问 · 3 轮硬上限"]
    TRI["triage_agent<br/>P0~P3 分级 · 双层安全"]
    EDU["education_agent<br/>MCP KB 检索 (HolaRAG)"]
    RIG["rights_agent<br/>权益查询 + 预约状态机"]
    TOOL["tool_agent<br/>只读工具并行执行域"]
    FIN["final_response<br/>聚合分段回复 + 剩余队列预告"]
    SYM --> SUP
    TRI --> SUP
    EDU --> SUP
    RIG --> SUP
    TOOL --> SUP
    EMG --> E([END])
    FIN --> E
```

要点：

- 所有子 Agent 处理完**回 supervisor**（意图队列出队推进），不直连 END——多意图逐个消化由同一循环承接；
- **FINISH 判断权收归代码**：意图队列空即收尾，不依赖 LLM「选择结束」，消除图不收尾风险；
- 死循环双保险：各子 Agent `answered` 守卫（无新用户输入的重复路由直接收尾）+ `recursion_limit`（默认 25）硬上限。

### 2.2 Supervisor 单轮处理流水线

```mermaid
flowchart TD
    A[进入 supervisor_node] --> B["全局记忆维护<br/>主信箱超 15 轮 → 折叠进 global_summary<br/>(RemoveMessage 物理删旧 · 失败降级不阻塞)"]
    B --> C{"need_emergency 已置位?"}
    C -->|是| Z1["emergency_response 急救终点"]
    C -->|否| D{"用户末条消息红旗正则命中 P0?"}
    D -->|是| Z2["清队 + 置位 → triage_agent<br/>(可打断 appointing)"]
    D -->|否| E{"pending_symptom_collect?"}
    E -->|是| Z3["symptom_agent (消费标记)"]
    E -->|否| F{"pending_triage?"}
    F -->|是| Z4["triage_agent (消费标记)"]
    F -->|否| G{"rights_memory.appointing?"}
    G -->|是| Z5["rights_agent (流程锁定)"]
    G -->|否| H{"MULTI_INTENT_ENABLED?"}
    H -->|"关 (回退通道)"| I["SupervisorDecision 单选路由"]
    H -->|开| J{"尾部是新的用户消息?"}
    J -->|"否 · 仅消化"| K["不拆解 · 直接面对队列"]
    J -->|是| L["意图拆解 MultiIntentDecision<br/>(异常 → 关键词兜底单意图 · 降级不中断)"]
    L --> M["规则层仲裁 arbitrate (纯函数)"]
    K --> N{"队列空?"}
    M --> N
    N -->|是| Z6["final_response 聚合收尾"]
    N -->|否| Z7["队首出队 → kind 映射路由<br/>(Command.update 原子合并)"]
```

### 2.3 多意图仲裁规则（安全 > 流程完整性 > 语义优先级）

`arbitrate()` 为**纯函数**（无 IO、不改写输入），六条规则顺序执行：

```mermaid
flowchart LR
    A["本轮拆解意图 + 旧队列"] --> B["① 白名单过滤<br/>kind 越界剔除 (防注入) + 告警"]
    B --> C{"② 急症清队<br/>emergency?"}
    C -->|是| D["旧队列与非急症意图整体丢弃<br/>triage 置顶 (priority=1)"]
    C -->|否| E["③ 同 kind 合并<br/>text 拼接 · priority 取最小 · 保首现序"]
    D --> H[新队列]
    E --> F["④ priority 升序稳定排序"]
    F --> G{"⑤ 流程锁定<br/>appointing 进行中?"}
    G -->|是| G2["rights 项锁定队首 (其余顺延)"]
    G -->|否| G3[顺延]
    G2 --> I{"⑥ 超过 5 项?"}
    G3 --> I
    I -->|是| J[截断 + 告警]
    I -->|否| K["整队替换写回 intent_queue"]
    J --> K
```

示例：「我头疼，帮我约洁牙，这天气适合出门吗」拆解为 `symptom(2)/rights(3)/weather(5)` 三意图入队——逐个消化、`final_response` 按【主题】分段回复并预告剩余队列（模板拼接零 LLM 成本），用户无需重述。

### 2.4 一次流式对话的完整生命周期

```mermaid
sequenceDiagram
    autonumber
    participant C as Chatte 前端
    participant G as DubheHub 网关
    participant Y as YiBot :8000
    participant S as LangGraph 编排
    participant M as mcp-servers
    C->>G: POST /agent/v1/chat/completions (Bearer access)
    G->>G: 验签 → Redis 限流 → 剥离伪造 X-User-Id → 注入身份头
    G->>Y: Authorization 原样透传
    Y->>Y: OBO 捕获 → TraceId → 访问日志 → 双源身份复核
    Y->>Y: LLM 配额前置检查 (超限 429 · 零 LLM 成本)
    Y->>S: graph.astream (thread_id = user-{uid}-{sid})
    S->>S: 意图拆解 → 仲裁 → 队首出队路由
    S->>S: 子 Agent 决策 (LLM 候选链容灾)
    S->>M: MCP 工具调用 (经网关通道 · OBO)
    M-->>S: 工具结果
    S-->>Y: 节点级增量 (reply 前缀 diff)
    Y-->>G: chat.completion.chunk 帧
    G-->>C: SSE 零改写透传 (心跳 / 双通道取消)
    Y->>Y: Token 计量入队 (常驻 worker 异步落 Redis)
    Y->>G: 可选计量上报控制面 (同批合并 · 失败不阻断)
```

- `POST /v1/chat/cancel` 幂等取消：按 `request_id` 寻址活跃流的驱动任务（asyncio），未知 / 已结束返回成功；
- `stream=false` 时返回 `chat.completion` JSON（兼容非流式客户端）；
- chunk 粒度为图节点级增量（`astream` values 的 reply 前缀 diff），网关零改写透传。

### 2.5 跨请求预约状态机（Checkpointer 持久化）

```mermaid
stateDiagram-v2
    [*] --> collect: RightsIntent 判定 appointing
    collect --> collect: 槽位缺失 → 追问 (一次一项)
    collect --> match: 姓名 / 手机 / 日期齐备
    match --> match: 无法唯一确定 → 列权益请选 (≤2 次)
    match --> verify: RightMatch 匹配 rightId
    match --> [*]: 连续 2 次失败 → 委婉终止
    verify --> loc: valid_right 核验通过
    verify --> [*]: 核验失败 → 话术终止
    loc --> store: 用户提供位置 → get_nearby_stores
    store --> submit: 用户选定门店
    submit --> [*]: appoint_service 下单 → 成功 / 已提交 / 失败话术
    collect --> [*]: 用户明确 cancel → 清槽终止
    loc --> [*]: 服务降级 / 两次失败 → 委婉终止
```

- 槽位抽取每轮由 `AppointingTurn` 结构化完成：脏值防御（不覆盖已填槽位）、序号消解（回「1」映射门店）、`intent=other` 自动回落查询流程；
- 状态经 Checkpointer 跨请求存活——用户中途关闭页面，回来续接流程无需重述；
- 任意轮急症消息（红旗 P0）立即打断预约流程（急症清队优先于流程锁定）。

### 2.6 MCP 工具调用与 OBO 行级权限

```mermaid
sequenceDiagram
    autonumber
    participant A as rights_agent / tool_agent
    participant CH as gateway_channel
    participant G as DubheHub 网关
    participant M as mcp-servers
    A->>CH: call_tool (get_right_list 等)
    CH->>CH: 本地参数校验 fail-fast 前置
    CH->>CH: 取 contextvar 中透传的用户令牌
    CH->>G: POST /agent/v1/mcp/yibot-tools<br/>method = 工具名 (JSON-RPC)<br/>Bearer agent-token + X-On-Behalf-Of
    G->>G: 验签 → Scope L1/L2 行级判定<br/>→ 凭证注入 (即焚) → 限流熔断
    G->>M: Nacos discovery 转发
    M-->>G: JSON-RPC result
    G-->>CH: result / 标准化错误码
    CH-->>A: 文本结果 或 业务话术<br/>(403 scope → 「当前用户无权」)
```

- OBO 链路：`GatewayContextMiddleware` 捕获透传 Authorization 至 `contextvar` → MCP 调用自动携带 `X-On-Behalf-Of` → 网关按用户 scopes 判定（**用户只能查自己的权益**）；
- 工具发现：控制面 `capability/list` TTL 缓存 + 显式失效；`tool_agent` 只读白名单（`queryWeather` / `get_nearby_stores`）；
- **知识库职责划分**：检索仅走 MCP `search_knowledge_base`（经网关通道，底层为 HolaRAG 引擎——MySQL 权威源 + Qdrant 向量 + ES BM25）；文档写入与管理由 HolaRAG 独立应用承担，YiBot 无本地向量库，检索未命中一律转接「采集→分诊」不编造。

## 3. 设计要点

| # | 设计决策 | 为什么这样设计 | 代码位置 |
|---|---|---|---|
| 1 | 状态标记硬路由四段 | LLM 路由存在漏判率，流程接续（采集→分诊、预约防漂移）必须由工程保证 | `orchestration/supervisor.py` |
| 2 | 急症优先于一切 | 安全 > 流程完整性：P0 红旗正则前置清队，可打断 appointing | `supervisor.py` + `triage_agent.pre_triage_check` |
| 3 | FINISH 判断权收归代码 | 队列空即收尾，不依赖 LLM 选择结束，消除图不收尾风险 | `supervisor.py` |
| 4 | 仲裁纯函数化 + 意图白名单 | 规则层硬编码不受 LLM 波动影响；越界 kind（含注入伪造）剔除，防越权路由 | `arbitrate()` / `INTENT_KIND_WHITELIST` |
| 5 | Agent 级串行 + 工具级并行 | 记忆一致性与时延的平衡点：互不依赖的只读工具走 parallel tool_calls | `sub_agent/tool_agent.py` |
| 6 | 分层记忆 | 全局 15 轮滚动窗口 + LLM 折叠摘要（`RemoveMessage` 物理删旧控 token）；四子 Agent 同构私有记忆（领域摘要 + 全量用户消息镜像，超 12 条折叠头部） | `struct/memory.py` |
| 7 | 折叠 / 拆解失败全程降级 | 记忆折叠与意图拆解是优化路径而非关键路径：失败留旧消息 / 退单意图，绝不中断会话 | `_maintain_global_memory` / `decompose_intents` |
| 8 | 检索为空不编造 | 医疗场景幻觉零容忍：知识库检索仅依赖 MCP `search_knowledge_base`（HolaRAG 单一权威源），未命中 / 不可用如实转介，越界硬路由转「采集→分诊」 | `education_agent.py` |
| 9 | LLM 故障三分法 + 候选链 | 404/401/余额类不可重试故障，重试纯拖时间；备选模型以结构化输出兼容为准入硬门槛；观察模式可先观测不切换 | `model/failover.py` / `fallback_wrapper.py` / `core/llm_errors.py` |
| 10 | 计量单点收口 | 单一 `CallbackHandler` 覆盖 supervisor / 子 Agent / 记忆折叠全部调用点（含网关不可见的进程内调用）；同步回调线程入队 + 常驻 worker 跨 loop 安全 | `model/callbacks/token_meter.py` |
| 11 | 配额前置拦截 | 进图之前 `quota.check`——超限 429 零 LLM 成本；80% 预警话术 | `api/chat.py` / `core/quota.py` |
| 12 | 双源身份复核 | 网关身份头采纳 + 本地复核（透传令牌验签 + jti 黑名单 + DB 禁用）：登出 / 吊销 / 封号的即时性由本层守住；开关关闭即全量回退本地验签 | `api/deps/auth.py` |
| 13 | 关键行为开关化 | `MULTI_INTENT_ENABLED` / `TRUST_GATEWAY_IDENTITY` / `QUOTA_ENFORCE` / `LLM_FAILOVER_ENABLED` 紧急回退不发版 | `config/settings.py` |
| 14 | 死循环守卫 | 子 Agent `answered` 标记（无新输入的重复路由直收尾）+ `recursion_limit` 双保险，防图空转 | `rights_agent.py` / `api/chat.py` |

## 4. 核心特性

### 4.1 五类执行域

| 执行域 | Agent | 特性 |
|---|---|---|
| 症状采集 | `symptom_agent` | 5 维结构化追问（部位/性质/时长/频率/诱因），独立进度判断器 + 3 轮硬上限 |
| 智能分诊 | `triage_agent` | P0~P3 紧急度 + 科室推荐；红旗正则前置与 LLM 分级**取更紧急者**；P0 直达急救通道 |
| 健康科普 | `education_agent` | 网关 MCP `search_knowledge_base`（HolaRAG 权威知识库）；未命中不编造，越界硬路由转「采集→分诊」 |
| 权益服务 | `rights_agent` | 网关 MCP 查权益/门店 + 跨请求预约状态机（槽位抽取→核验→选店→下单，Checkpointer 持久化） |
| 只读查询 | `tool_agent` | 消化 weather 等只读意图：白名单工具 parallel tool_calls，零记忆槽写入 |

### 4.2 生产级底座

| 特性 | 实现 |
|---|---|
| 网关格式令牌签发 | access 含 `sub`/`scopes`（`build_user_scopes` 按用户生成 `rights:{uid}:read/write` 等），密钥 = 根密钥 K；登录响应结构不变（前端无感）；refresh 独立密钥不经网关 |
| 知识库管理写授权 | **知识库管理员**（`user.kb_admin=1`）的 access 令牌额外含 `kb:*:write`——这是知识库管理面（编辑/软删/恢复/重建索引）的**功能授权**；**能管哪些业务域由 RAG 引擎的授权映射（可见范围）决定**，引擎按「scope 命中 ∧ 业务域 ∈ 可见范围」两道闸门判定。加列脚本：`scripts/migrate_kb_admin.py`（幂等）。<br>**收权时效**：scope 在令牌签发时固化，取消管理员标记不会立刻收回已签发令牌里的写 scope（access TTL 默认 30 分钟），续期时按当前标记重新签发 |
| JWT 双令牌 | 双密钥分离 + Redis 原子轮换（GETDEL 单次有效）+ 登出吊销 + DB 禁用复核 |
| OBO 行级数据权限 | 中间件捕获透传 Authorization 至 contextvar → MCP 调用自动携带 `X-On-Behalf-Of` → 网关按用户 scopes 判定 |
| MCP 网关通道 | `method` = 工具名 JSON-RPC + 全错误码映射（403 scope →「当前用户无权」话术）；能力集市 TTL 缓存发现；本地参数校验 fail-fast 前置 |
| OpenAI 兼容 SSE | `POST /v1/chat/completions`（chunk 帧序列 + [DONE]，X-Request-Id 贯穿，`stream=false` JSON 兼容）+ `POST /v1/chat/cancel`（幂等取消） |
| LLM 多模型容灾 | `LLM_PROVIDERS` 候选链（未配置回退 GLM 单候选）+ 故障分类（RETRYABLE / SWITCHABLE / FATAL_BIZ）+ 共享熔断（3 次失败 / 300s 冷却）+ 探活准入与半开探测 + 结构化降级（结构化通道 → 同候选文本重试 → 换候选）；出站调用网关不可见 |
| 全局 Token 计量 | 单一 CallbackHandler 覆盖全部调用点；跨 loop 安全（队列 + 常驻 worker）；可选上报控制面（同批合并、失败不阻断） |
| LLM Token 日配额 | 进图之前 429 前置拦截（默认 50000 token/日）；`/user/quota` 用量查询 |
| 全链路可观测 | trace_id 贯穿（网关→日志→响应体）+ 结构化日志（event 维度）+ `/llm/status` 模型健康可见 |

## 5. 接口一览

| 分组 | 路径 | 说明 |
|---|---|---|
| 配额（网关 auth） | `GET /user/quota` | 用量查询（入参与响应结构不变） |
| 身份（已迁 user-center） | `POST /oauth/authorize` `/oauth/token` `/oauth/logout` | 登录 / 续期 / 吊销（**由 user-center 承载**，本仓不再提供） |
| OpenAI 兼容（网关 sse） | `POST /v1/chat/completions` `/v1/chat/cancel` | 流式 chunk+[DONE] / 幂等取消 |
| 问诊（网关 auth） | `GET /chat/agent` `/chat/llm` `/chat/message/save` `/chat/session/*` | 多 Agent 问诊 / 消息 / 会话（属主校验） |
| 模型健康 | `GET /llm/status` | 候选链 / 熔断状态 / 当前主模型 |
| MCP 工具 | 经 DubheHub `/agent/v1/mcp/yibot-tools` | 6 工具（天气 / 权益 / 核验 / 预约 / 门店 / 知识库） |

统一响应 `{code, msg, data, trace_id}`；业务码：`0` 成功 / `40101-40105` 鉴权（未登录 / 过期 / 无效 / 吊销 / 凭证错误）/ `42901` 配额 / `50000` 系统。

### 5.1 对接方法（谁调本系统、怎么调）

| 调用方 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| Chatte 前端 | `/agent/v1/chat/completions`（经网关 sse） | `Authorization: Bearer {用户 access}` | OpenAI 兼容 chunk 流 + `[DONE]`；网关心跳 `: keepalive` 按 SSE 规范忽略 |
| Chatte 前端 | `/chat/agent` `/chat/llm` `/chat/session/*` `/chat/message/save`（经网关 auth） | 同上 | 多 Agent 问诊 / 会话 / 消息；网关注入 `X-User-Id` / `X-User-Scopes` 身份头 |
| Chatte 前端 | `/user/quota`（经网关 auth） | 同上 | 配额查询（入参与响应结构不变） |
| 网关 → 本系统 | `/v1/chat/completions` `/v1/chat/cancel` | 网关转发 + 身份头 | 网关剥伪造头后注入真实身份头；本系统双源复核（采纳头 + 本地验签 + jti 黑名单） |
| 本系统 → 网关 | `/agent/v1/mcp/yibot-tools` | `agent-token` + `X-On-Behalf-Of: {用户 access}` | 6 个 MCP 工具；行级数据权限以 OBO 用户 scopes 为准 |

**令牌消费约定**（本系统只做**复核**，不签发）：

| 声明 | 本系统的用法 |
| --- | --- |
| `sub` / `uid` | 用户唯一标识（`user-{uid}-{session_id}` 组 thread_id，**格式不可变更**） |
| `scopes` | 资源级授权（`rights:{uid}:read` / `kb:{域}:write` …），越权即 403 |
| `type` | 区分 access / id_token（复核层拒绝把 id_token 当 access 用） |
| `jti` | 吊销黑名单键（`auth:deny:{jti}`），登出/封号即时生效 |
| `mobile` / `role` | 业务上下文（不作为鉴权依据） |

**调用示例**：

```bash
# 前端视角：问诊（经网关）
curl -N http://127.0.0.1:19080/agent/v1/chat/completions \
  -H "Authorization: Bearer $USER_ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"model":"agent","messages":[{"role":"user","content":"我头痛三天了"}],"stream":true}'

# 本系统视角：调网关的 MCP 路由（服务身份 + 用户委托）
curl -X POST http://127.0.0.1:19080/agent/v1/mcp/yibot-tools \
  -H "Authorization: Bearer $AGENT_TOKEN" \
  -H "X-On-Behalf-Of: $USER_ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_knowledge_base","arguments":{"query":"感冒"}}}'
```

**接入自检**：`scripts/test_mcp_gateway_offline.py`（网关通道离线自测）· `scripts/check_layering.py`（依赖方向）·
`docs/网关对接改造.md`（代码级事实索引）。

## 6. 注意点

### 6.1 部署与配置（`.env`，模板见 `.env.example`）

- **本仓无签发密钥**：验签公钥来源二选一——`USER_CENTER_JWKS_URL`（用户中心 JWKS 端点，按 kid 匹配 + 缓存，推荐）或 `USER_CENTER_JWT_PUBLIC_KEY`（静态 PEM 公钥，离线部署）；两者都配时以静态 PEM 优先。网关侧验签密钥同步切 RS256 / JWKS（DubheHub 路由 `jwt_secret` 不再用于用户令牌）；
- `LLM_PROVIDERS` 为 JSON 数组候选链（有序），未配置自动回退 `GLM_*` 单候选（零配置迁移）；备选模型须先通过**结构化输出兼容验证**再纳入候选；
- MySQL / Redis / `AMAP_KEY` 等全部经环境变量注入，密钥禁止入库入码。

### 6.2 运行与运维

- **`thread_id` 格式不可变更**：`user-{uid}-{session_id}` 与 Checkpointer 存量数据绑定，改动即丢历史会话状态；
- 开关回退（不发版）：`MULTI_INTENT_ENABLED=false` 回单选路由、`TRUST_GATEWAY_IDENTITY=false` 回全量本地验签、`QUOTA_ENFORCE=false` 停拦截（计量照常）、`LLM_FAILOVER_ENABLED=false` 观察模式；
- `recursion_limit` 默认 25（`ORCH_RECURSION_LIMIT`）：图异常空转时的最终熔断；
- 计量上报控制面失败不阻断对话（仅告警日志）；
- 部署顺序：先起 MySQL / Redis / HolaRAG（知识库引擎）/ mcp-servers 与 DubheHub 网关，再起 YiBot（lifespan 探活 / 预热失败不阻塞启动，但相关功能降级）。

### 6.3 已知限制

- 分诊建议与科普内容**不能替代执业医师诊断**（见免责声明）；
- 知识库检索**仅依赖** MCP `search_knowledge_base`（底层 HolaRAG）：服务不可用或检索未命中时，科普链路一律转接「采集→分诊」，不降级本地检索、不编造；文档写入与管理须在 HolaRAG 应用侧操作；
- 意图拆解 LLM 失败时降级为单意图（关键词兜底），该轮多意图能力退化为单选——行为可观测（`degraded` 标记）但不显式告知用户；
- Agent 级执行保持串行（记忆一致性优先），仅工具级并行——多意图整体时延为各意图串行之和；
- `stream=false` 兼容路径返回整段 JSON（非 token 级流式）；
- 意图队列随会话 Checkpointer 存活，**跨会话不共享**。

## 7. 启动流程

### 7.1 前置依赖

| 组件 | 地址 | 必需 | 说明 |
| --- | --- | --- | --- |
| Python | 3.13（`.venv`） | ✅ | FastAPI + LangGraph/LangChain + pyjwt + alembic |
| MySQL | `:3306` | ✅ | 业务表 + LangGraph Checkpointer |
| Redis | `:6379` | ✅ | 会话 / 令牌 / 配额计数 |
| DubheHub 网关 | `:19080` | ✅ | 唯一入口（控制面 :18081 + 一次性注册） |
| user-center | `:18090` | ✅ | 身份域：JWKS 公钥来源（`USER_CENTER_JWKS_URL`） |
| mcp-servers | `:8090` | 工具能力必需 | 6 个 MCP 工具；经网关 `/agent/v1/mcp/*` |
| HolaRAG | `:8080` | 知识库检索必需 | 检索后端；不可用时科普链路降级转「采集→分诊」 |
| LLM 供应商 | `LLM_PROVIDERS` | ✅ | JSON 数组候选链（有序）；未配置回退 `GLM_*` 单候选 |

### 7.2 启本系统

```bash
cp .env.example .env   # GLM/MySQL/Redis/AMAP/USER_CENTER_JWKS_URL 等
.venv/bin/pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

### 7.3 全系统启动顺序（自底向上）

```
1. MySQL :13306（开发库）+ Redis :6379
2. DubheHub 网关 :19080（docker compose）+ 控制面 :18081
3. user-center :18090（AS / JWKS）
4. HolaRAG :8080 · mcp-servers :8090
5. YiBot :8000   ← 本系统
6. Chatte :5173 · Station :5174（前端）
```

> 顺序不可颠倒：本仓的验签公钥来自 user-center 的 JWKS；工具调用与知识库检索都经网关。

### 7.4 验证

```bash
curl -s http://127.0.0.1:8000/llm/status            # 模型候选链 / 熔断状态
.venv/bin/python -m pytest tests/ -q                  # 全量测试
.venv/bin/python scripts/check_layering.py            # 依赖方向零违规
```

## 8. 测试与质量

```bash
.venv/bin/python -m pytest tests/ -q                  # 314 项全绿（TDD 红→绿可追溯）
.venv/bin/python scripts/check_layering.py            # 依赖方向静态检查（api→orchestration→model/tools→data）
.venv/bin/python scripts/test_mcp_gateway_offline.py  # 网关通道离线自测
```

覆盖矩阵（节选）：JWT 全场景（篡改 / 过期 / 轮换 / 吊销 / 禁用 / 网关格式）、双源身份（采纳 / 复核 / 一致性 / 回退开关）、多意图（拆解 / 仲裁六规则 / 队列出队 / e2e）、网关通道（组包 / 解析 / 全错误码 / OBO）、SSE 端点（chunk / 取消 / 配额不进图）、OBO 行级权限、配额超限零调用断言、LLM 容灾（候选链 / 熔断 / 探活 / 结构化降级）、编排私有记忆断点续问、依赖方向零违规。

## 相关文档

- 平台技术架构全景：[`docs/平台技术架构文档.md`](./docs/平台技术架构文档.md)
- 统一网关对接方案：[`docs/网关对接改造.md`](./docs/网关对接改造.md)（终态方案 + 代码级事实索引）
- 专项设计：[`docs/多意图编排技改.md`](./docs/多意图编排技改.md) · [`docs/模型降级容灾技改.md`](./docs/模型降级容灾技改.md) · [`docs/四层架构技改.md`](./docs/四层架构技改.md)
- 变更管理（OpenSpec）：[`openspec/changes/`](./openspec/changes/)（进行中与已归档变更）

## 免责声明

本项目用于多 Agent 编排技术与医疗信息分诊场景的**学习与研究演示**。分诊建议与科普内容不能替代执业医师诊断，紧急情况请立即拨打 120 或前往最近医院急诊科。