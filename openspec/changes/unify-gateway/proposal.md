# 提案：YiBot / mcp-servers 接入 DubheHub 统一网关（终态一次性落地）

## 背景动因

1. **MCP 工具调用失控风险**：mcp-servers（6 个 MCP 工具：天气/权益/核验/预约/门店/知识库检索）目前被 YiBot 经 Nacos 直连调用，无统一鉴权、无数据权限、无审计——工具的行级数据权限（如"用户只能查自己的权益"）完全依赖调用方自觉，凭证散落在各调用点；
2. **横切能力重复建设**：YiBot 自建了进程级 MCP 网关（Nacos 订阅 + 实例熔断 + 负载均衡）、自有 APISIX 边缘网关（CORS/限流/熔断）与独立 JWT 体系，与已建成的 DubheHub Agent 网关中台（鉴权/Scope 权限/限流/熔断/凭证托管/审计）职责重叠，双轨维护成本高；
3. **DubheHub 网关已具备生产级能力但从未接通真实业务**（数据面 76/76、控制面 65/65 测试绿，端到端集成组 11 待启动），需要一次真实业务接入完成实战验收；
4. **推迟不做的影响**：对话流量持续绕开网关（无 SSE 流治理/取消/心跳）；数据权限缺口持续存在（agent 凭证泄露即可查全量数据）；两套网关双轨漂移加剧。

需求来源：架构统一决策（详见《网关对接改造.md》V2.0，含代码级事实索引）。**不分版本演进，一次性收敛到统一网关终态。**

## 当前现状

- **YiBot**（Python FastAPI + LangGraph）：自有 JWT 双令牌（access claims 为 uid/mobile/role/type/jti，**无 sub/scopes，密钥与网关无关**）；自有 APISIX（standalone，deploy/ 三件套：登录限流/聊天限速/熔断/CORS）；进程级 MCP 网关（tools/mcp_gateway：Nacos 订阅 + 实例注册表熔断 + 三策略 LB）；LLM Token 日配额（Redis 按用户按日，进图前拦截）；主对话接口 GET /chat/agent 同步 JSON，**SSE 流式未实现**；
- **mcp-servers**（Java SpringAI，标准 MCP Streamable HTTP，单端点 POST /mcp）：注册于 Nacos（服务名含 U+2011 特殊连字符）；**协议与网关不匹配**——DubheHub 网关把 JSON-RPC method 当裸工具名透传，全插件无 tools/call/initialize 处理，直接对接必然 Method not found；
- **DubheHub**：APISIX 数据面（Lua 插件链）+ SpringBoot 控制面；存在生产缺口——ConfigStore 仅内存实现、策略推送键与网关读取键不对齐、无 agent-token 签发接口、限流为 worker 内存态、SSE 并发保护仅 agent 粒度；OBO 委托模式的用户 Token 与 Authorization 使用同一密钥验签；
- **Chatte 前端**（独立仓库）：当前指向 YiBot 自有 APISIX :9080。

## 目标与非目标

✅ 本次目标（可验证、本次必须落地）
- mcp-servers 全部 6 个工具调用收口 DubheHub 网关：JWT 鉴权 + Scope 权限（L1 本地/L2 高危写在线裁决）+ 限流/熔断/重试管控 + 凭证信封托管即焚注入 + 审计哈希链全链路生效；
- 统一身份契约落地：网关根密钥 K 三处同源；YiBot 用户 access 增加 sub/scopes claims（升级为网关架构中的 session-service 角色）；OBO 委托模式实现行级数据权限（用户只能查自己的权益）；agent-token 由控制面签发；
- Chatte→YiBot 对话流量经网关 SSE 链路：YiBot 新增 OpenAI 兼容流式端点，网关心跳/双通道取消/终止事件闭环；
- 服务发现与负载均衡下沉：APISIX 原生 Nacos discovery + balancer + 健康检查（多实例分流、故障摘除）；
- YiBot 侧被替代代码**全部删除**：自有 APISIX（deploy/ 整目录 + 注入脚本 + CORS 中间件）、Nacos 订阅、实例 LB/熔断（共 9 类，见纳入范围）。

❌ 非目标（明确本次不做，控制范围蔓延，后续迭代）
- 网关侧 Token 配额拦截/配额看板（DubheHub P2 路线）：Token 计量与拦截保留在 YiBot 进程内（计量数据源在 LLM 回调，含网关不可见的进程内调用），仅新增可选上报；
- 熔断统计 Redis 共享化（维持单 worker + 阈值折算，与限流 Redis 化同机制的扩展项）；
- 云 KMS 接入（首版沿用 LocalDevKms，信封加密语义完整）；
- LLM 容灾（出站调用网关不可见）、Agent 记忆/编排逻辑（与本变更正交）；
- YiBot GET /chat/agent 旧接口下线（保留并存，前端逐步迁移）。

## 能力清单

### 新增能力
- `gateway-mcp-tools`：MCP 工具调用统一网关收口——所有外部工具调用经网关完成身份鉴权、Scope 数据权限判定（含高危写在线裁决）、凭证托管注入与全量审计
- `gateway-identity`：统一身份契约——网关格式令牌（sub/scopes）、双源身份采纳与复核（吊销/禁用即时性）、OBO 委托模式行级数据权限
- `gateway-chat-stream`：OpenAI 兼容流式对话链路——经网关的 SSE 对话（心跳保活/双通道取消/标准化终止事件/配额前置拦截）
- `gateway-discovery`：MCP 服务发现与负载均衡下沉网关——多实例分流、健康检查、故障自动摘除

### 修改已有能力
- `access-auth`（定义于 prod-arch-refactor 变更）：access 令牌签发对齐网关格式（新增 sub/scopes claims、密钥切换为网关根密钥）；身份校验改为"网关身份头采纳 + 黑名单/禁用复核"双源模式；refresh 体系与登录/续期/吊销语义不变

### 下线移除能力（无则删除本段）
- `edge-apisix-gateway`（YiBot 自有边缘网关：deploy/ 配置三件套、apisix_admin_setup.py、CORS 中间件、APISIX 环境变量）：被 DubheHub 统一网关替代，随本变更删除；
- `mcp-instance-discovery`（进程内 Nacos 订阅 + 实例注册表熔断 + 负载均衡：nacos_subscriber.py、instance_registry.py、gateway 实例选择逻辑、NACOS_* 配置）：被网关 discovery + 流量治理替代，随本变更删除。

## 纳入范围 / 排除范围

### 纳入范围
- **mcp-servers 仓库**：新增网关直连端点（POST /gateway/mcp：来源凭证校验 + method=工具名分发到既有 @McpTool 方法）；服务名特殊连字符修复；健康探活端点；配套单元测试；
- **DubheHub 仓库**：控制面生产缺口补齐（etcd 配置存储、策略同步推送、agent-token 签发、计量接收端点）+ 配套测试；数据面新增业务路由鉴权模式（auth mode）、限流 Redis 后端、SSE 并发用户维度、Nacos discovery 配置；生产路由注册脚本与统一 e2e 验收脚本；
- **YiBot 仓库**：令牌签发对齐与双源身份复核；OBO 委托透传；MCP 调用切换网关通道；OpenAI 兼容 SSE 端点与取消接口；Token 计量可选上报；**9 类删除**（deploy/ 整目录、apisix_admin_setup.py、CORS 中间件、nacos_subscriber.py、instance_registry.py、gateway 实例选择/重试/熔断逻辑、APISIX_*/NACOS_* 配置段、离线自测脚本改写、对应测试调整）+ README/docs 对齐；
- **部署与注册动作**：6 工具元数据注册、网关凭证托管（信封加密）、agent-token 签发、网关根密钥 K 三处同源注入、控制面内网隔离生产配置；
- **灰度与回滚**：发布安全序（网关路由先加并验证 → 前端切换 → 最后删除）+ git tag 回滚点（详见 design）。

### 排除范围
- Chatte 前端仓库改造（base_url 切换、SSE 解析适配）——外部依赖项，验收可用 curl 模拟，前端实际切换另行安排；
- DubheHub P2 配额看板、流量镜像/故障注入（P3）、云 KMS、多 worker 共享熔断统计；
- YiBot 记忆/编排/检索能力的任何改动；
- 历史 APISIX 演练文档的存档处理（仅从 README 引用中摘除活跃描述）。

## 依赖项

- **DubheHub 仓库**（本变更一并交付其生产缺口补齐；EtcdConfigStore 依赖 etcd 部署，复用 DubheHub deploy/ 既有 docker-compose 环境）；
- **mcp-servers 仓库**（Java 17 + Maven；本地联调依赖 MySQL/RocketMQ/Qdrant/Nacos，任一不可用不阻断启动）；
- **基础设施**：etcd、Nacos（服务发现源）、MySQL（控制面 Flyway 迁移 + YiBot 既有）、Redis（限流共享计数 + YiBot 黑名单/配额）；
- **网关根密钥 K**：部署侧同源注入三处（网关路由 / YiBot / 控制面签发）；
- **Chatte 前端**（外部依赖，非阻塞）：base_url 与 SSE 适配；
- 与 in-progress 变更 llm-failover / prod-arch-refactor 无任务交叠（本变更不动 LLM 容灾；access-auth 能力修改以其语义为基线增量演进）。

## 待确认问题

<!-- 已全部闭环（2026-11-20 评审确认），无遗留待确认问题 -->

- **跨仓库交付边界**：✅ 已确认——DubheHub 生产缺口补齐（EtcdConfigStore / 策略同步推送 / agent-token 签发 / 计量接收）**随本变更一并交付**，三仓库（YiBot / mcp-servers / DubheHub）同一发布窗口落地；
- **Chatte 切换时点**：✅ 已确认——**不设并行观察期**，后端与网关侧验收全绿后 Chatte 直接切换 base_url，随后立即执行 YiBot 侧删除（发布安全序第 4→5 步连续执行）。


## 初步风险预判

- 一次性切换面大（3 仓库 + 前端依赖）：以发布安全序 + git tag 回滚点 + YiBot 双源身份本地验签兜底缓解（详见 design 灰度与回滚章节）；
- 网关根密钥 K 分发三处，泄露面扩大：部署侧同源注入 + 轮换演练纳入验收；
- 网关验签无吊销语义（无状态设计）：由 YiBot 复核层（jti 黑名单 + DB 禁用）兜底，access TTL 30 分钟限缺口上界；
- 协议桥接引入非标准端点（/gateway/mcp）：服务端来源凭证校验 + 网络隔离双防线，标准 /mcp 端点保留供调试；
- Nacos 注册 IP 可能回环导致网关容器不可达：验收前置检查项。

## 验收信号

- **MCP 通道**：合法调用经网关返回工具结果（含结构化内容）；无凭证 401、scope 不命中 403（含 expected/missing）、高危写经 L2 在线裁决（控制面不可达 fail-safe 拒绝）；凭证调用后即焚（日志/内存全文检索零命中）；审计按 traceId 可检索且哈希链校验通过；
- **OBO 行级权限**：用户 A 的令牌查自己的权益 200、查用户 B 的 403；
- **对话链路**：Chatte 经网关建立 SSE 流，心跳帧存在、双通道取消以标准化终止事件收尾；网关身份头注入且伪造头被剥离；
- **吊销即时性**：登出（jti 入黑）后令牌网关验签通过、YiBot 复核拒绝；
- **服务发现**：mcp-servers 双实例网关分流，单实例故障自动摘除无 5xx；
- **删除完整性**：YiBot 仓库 grep APISIX/Nacos 订阅引用归零（文档存档除外），pytest 全绿、依赖方向静态检查通过，直连 8000 本地开发路径仍可用；
- **回归**：三仓库既有测试套件全绿（YiBot pytest / DubheHub mvnw + lua tests / mcp-servers mvnw）。
