# 技术方案：YiBot / mcp-servers 接入 DubheHub 统一网关（unify-gateway）

## 上下文

- **上游工件**：`proposal.md`（评审通过，两项决策已闭环：三仓库一并交付、不设观察期）；specs ×5（`gateway-mcp-tools` / `gateway-identity` / `gateway-chat-stream` / `gateway-discovery` / `access-auth` delta，评审通过）；
- **完整设计素材**：《网关对接改造.md》V2.0（仓库根目录，含代码级事实索引，本方案为其工程化落地）；
- **三仓库现状约束**（已核实代码事实）：
  - DubheHub 网关把 JSON-RPC `method` 当裸工具名透传（全插件无 `tools/call`/`initialize`）→ 必须服务端桥接；
  - `owner_param` 仅顶层取值 → `appoint_service` 资源粒度走 L2；
  - OBO 头与 Authorization 同一 secret 验签 → 统一根密钥 K 后无需 token 交换；
  - 控制面 ConfigStore 仅内存实现、策略推送键与网关读取键不对齐、无签发接口 → 生产缺口 G1-G3；
  - 网关限流内存态（G5）、SSE 并发 agent 粒度（G6）；
  - mcp-servers 服务名含 U+2011 连字符（G4）；YiBot access claims 无 sub/scopes。
- **技术栈**：数据面 Lua（APISIX 3.19 插件）/ 控制面 Java 17 + SpringBoot + MyBatis + Flyway + jetcd / mcp-servers Java 17 + SpringAI / YiBot Python 3.13 + FastAPI + LangGraph；
- **基础设施**：etcd、Nacos、MySQL、Redis、KMS（首版 LocalDevKms）。

## 目标 & 非目标

✅ 技术目标
- 网关成为唯一流量入口：MCP 调用（agent-token/OBO）、对话 SSE、业务路由（auth 模式）三类链路全部经 DubheHub；
- 统一身份：根密钥 K 三处同源；YiBot 签发网关格式 access（sub/scopes）；控制面签发 agent-token；
- 生产缺口 G1-G6 全部补齐（etcd 配置存储、策略同步、签发、计量接收、限流 Redis 后端、SSE 用户维度）；
- 可回滚：每个切换点都有明确回退手段（信任开关 / 路由摘除 / git tag revert）；
- 删除完整性：YiBot 中 APISIX 与 Nacos 订阅相关代码归零（`grep` 校验）；
- 可观测：traceId 贯穿前端→网关→后端→MCP；审计哈希链可校验。

❌ 本次不做的技术改造
- 熔断统计 Redis 共享化（单 worker + 阈值折算）；
- 云 KMS 接入（LocalDevKms，接口已抽象）；
- 网关侧 Token 配额拦截与看板（DubheHub P2）；
- Chatte 前端仓库改造（外部依赖，curl 模拟验收）；
- YiBot 记忆/编排/检索/LLM 容灾改动（正交）。

## 方案选型与对比

| 决策点 | 候选与结论 |
| ---- | ---- |
| **MCP 协议桥接** | A. mcp-servers 网关直连端点（**选用**：method=工具名直分发，网关零改动、无会话负担、来源凭证双防线）；B. 网关翻译 `tools/call`（需处理 MCP 会话/Mcp-Session-Id，DubheHub 大改、不确定性高）；C. 独立桥服务（多一部署组件与故障点） |
| **用户令牌互通** | A. 签发对齐同密钥 K（**选用**：YiBot 升格 session-service，一份令牌三处使用；登录响应不变前端无感）；B. token 交换（多一跳、需缓存管理）；C. 网关多 issuer 验签（破坏单一信任根，且 YiBot 仍缺 scopes） |
| **限流共享计数** | Redis + 服务端 lua 原子 `refill+take`（**选用**：单 key 一次 RTT，多 worker 一致；memory 后端保留供测试）；对比：etcd 计数（watch 延迟、写放大）、内存折算（多节点失真） |
| **服务发现** | APISIX 原生 nacos discovery（**选用**）；对比：静态节点（多实例需手工运维）、YiBot 侧保留订阅（调用已收口网关，无意义且双轨） |
| **策略下发** | 控制面聚合 t_mcp_tool 推 etcd 新键 `/apisix/agent_gateway/policy/{mcp_id}`（**选用**，网关 policy_cache 既有读取路径）；不动既有全量键 `agent-gateway/config`（e2e 零回归） |

## 架构设计

```mermaid
flowchart LR
    C[Chatte 前端] -->|用户access| GW[DubheHub APISIX 统一网关]
    subgraph GW[网关插件链]
        GW1[auth 模式：验签→Redis限流→剥离/注入身份头] --> GW2[sse 模式：建流→心跳/超时/取消→透传]
        GW1 --> GW3[mcp 模式：验签→scope L1/L2→凭证注入→熔断→discovery 转发]
    end
    GW -->|Authorization 透传| Y1[YiBot :8000<br/>=session-service 角色<br/>签发/续期/吊销/复核/配额]
    GW2 -->|SSE| Y2[YiBot /v1/chat/completions<br/>OpenAI 兼容流式 + cancel]
    GW3 -->|X-MCP-Token 注入| M[mcp-servers :8090<br/>/gateway/mcp 分发 @McpTool]
    Y1 -.->|agent-token + OBO| GW3
    GW -.->|etcd 策略/凭证解密/L2裁决/审计/计量| CP[控制面 agent-gateway-control<br/>EtcdConfigStore·GatewayConfigSync·AgentToken·Metering]
    M -.->|注册| N[Nacos]
    GW -.->|discovery 同步| N
```

- **调用链（MCP）**：YiBot 子 Agent → mcp_gateway（网关通道）→ 网关 mcp 模式（鉴权→scope→凭证→discovery 选实例）→ mcp-servers `/gateway/mcp`（验来源凭证→分发）→ 原路返回；
- **调用链（对话）**：Chatte → 网关 sse 模式 → YiBot OpenAI 端点（astream 流式）；取消双通道（TCP 断连 / cancel API）→ 网关转发 YiBot cancel → asyncio 任务取消；
- **调用链（业务）**：Chatte → 网关 auth 模式（注入 X-User-Id/X-User-Scopes）→ YiBot 既有路由（双源身份采纳+复核）；
- **配置链**：控制面工具注册事件 → GatewayConfigSyncService 聚合 → etcd（txn 防旧覆新）→ 网关 watch 热加载。

## 存储设计

### MySQL 表变更（控制面，Flyway `V2__unify_gateway_support.sql`）
- `t_agent_token_audit`（新增）：id、agent_id、scopes、ttl_minutes、issued_at、issuer、trace_id——签发留痕（索引：agent_id, issued_at）；
- `t_metering_report`（新增）：id、uid、report_date、tokens、source、created_at——计量上报落地（索引：uid+report_date 唯一约束 + 聚合替换语义：同日同源 upsert 累加）；
- 既有表不动：`t_mcp_tool` / `t_authz_policy` / 凭证表 / 审计表（沿用）。
- YiBot 无表变更（用户/会话表沿用）。

### Redis 缓存设计
| Key | 归属 | 语义 | TTL |
| ---- | ---- | ---- | ---- |
| `auth:deny:{jti}` | YiBot（既有不变） | 登出吊销黑名单 | 剩余有效期 |
| `auth:refresh:{jti}` | YiBot（既有不变） | refresh 白名单（GETDEL 轮换） | 7d |
| `quota:llm:{uid}:{date}` | YiBot（既有不变） | 当日 Token 用量 | 48h |
| `rl:{route}:{dim}:{id}` | 网关（新增） | 令牌桶状态（lua 脚本原子维护 tokens/last_refill） | 2×burst/rate 上界（脚本内判） |

- 网关 Redis 与 YiBot Redis 键空间天然隔离（前缀不同），可共实例或分实例（部署项，建议分实例防互相影响）；
- 限流键淘汰：脚本内惰性回收（过期桶不活跃即被 TTL 清除），无穿透/击穿面（非缓存语义）。

### etcd（控制面 → 网关）
- `/apisix/agent_gateway/policy/{mcp_id}`（新增键）：`{version(epochMs), timeouts{tool:sec}, tools{name:{level, required_scopes[], owner_param}}}`；txn `mod_revision` 比对防旧覆新；
- etcd 不可用：控制面保留最近配置只读告警；网关本地缓存兜底继续转发存量流量、停止接受新配置（既有语义）。

## 接口契约

### 网关路由（register_prod_routes.sh）
| 路由 | 模式 | 上游 | 鉴权 |
| ---- | ---- | ---- | ---- |
| `/agent/v1/mcp/yibot-tools*` | mcp | nacos:`mcp-tool-server` + proxy-rewrite `/gateway/mcp` | agent-token(+OBO) |
| `/agent/v1/chat/completions` | sse | YiBot `/v1/chat/completions` | 用户 access |
| `/agent/v1/chat/cancel` | sse_cancel | YiBot `/v1/chat/cancel` | 用户 access |
| `/user/login`、`/user/token/refresh` | 直通（仅限流） | YiBot | 免鉴权 |
| `/user/*`、`/chat/*`、`/rag/*` | auth（新增） | YiBot | 用户 access（剥离外部 X-User-Id → 注入网关身份头） |

### mcp-servers 新增
- `POST /gateway/mcp`：入参 `{"jsonrpc":"2.0","id":N,"method":"<工具名>","params":{...}}` + 头 `X-MCP-Token`（来源凭证）；成功 `{"jsonrpc":"2.0","id":N,"result":{"content":[...],"structuredContent":...}}`；错误 `-32601/-32602/-32603`；凭证缺失/不匹配 401；`mcp.gateway-auth.enabled=true` 且 token 空 → fail-safe 全拒。
- `GET /actuator/health`：探活端点（新增依赖）。

### 控制面新增（均 /internal，受 IP 白名单 + X-Internal-Token 保护）
- `POST /internal/agent/token` `{agentId, scopes[], ttlMinutes}` → `{token, expiresAt}`（HS256/K）；
- `POST /internal/metering/report` `{uid, date, tokens, source}` → `{ok:true}`（同日同源幂等累加）。

### YiBot 新增/修改
- 新增 `POST /v1/chat/completions`（OpenAI 兼容，`X-Request-Id`；SSE chunk + `[DONE]`；配额前置）与 `POST /v1/chat/cancel {request_id}`（幂等）；
- 修改 `/user/login`、`/user/token/refresh`：**响应契约不变**，内部签发格式变更（+sub/+scopes/密钥 K）。

## 异步流程设计

- **本变更不新增 MQ**（既有 RocketMQ 属 mcp-servers RAG 链路，不动）；
- 计量上报：YiBot 进程内计量 worker 完成本地入账后，可选同步 HTTP 上报控制面（`METERING_REPORT_ENABLED`，默认开）；失败仅 ERROR 日志不重试不阻断（与本地计量"失败不影响主流程"语义一致）；
- 审计上报：沿用网关数据面既有批量上报机制（log 阶段聚合 → 控制面 ingest → 哈希链落库）。

## 分布式事务 & 一致性策略

无跨服务分布式事务场景（工具调用为单次请求-响应，无跨库写）。一致性保障点：

| 一致性点 | 机制 |
| ---- | ---- |
| 配置下发不回退 | etcd txn `mod_revision` 比对（putIfNewer），旧版本事件不覆盖新配置 |
| 凭证零残留 | 注入即焚：调用结束清除内存引用（含请求视图/密钥结构）；日志侧脱敏 |
| 审计防篡改 | 哈希链（既有 AuditHasher/ChainVerifier），凭证字段入库前剥离 |
| 限流原子性 | Redis 服务端 lua 单脚本完成 refill+take，多 worker 并发无竞态 |
| 令牌轮换原子性 | refresh GETDEL（既有）；agent-token 新旧并存至各自过期 |
| 计量幂等 | 同日同源上报 upsert 累加（唯一约束兜底） |

## 限流、熔断、降级（网关侧规则基线）

| 路由 | 维度 | 基线阈值 | 后端 |
| ---- | ---- | ---- | ---- |
| `/user/login` | IP | 20/min | Redis |
| auth 业务路由 | `user:{sub}` | 120/min + burst 40 | Redis |
| MCP 路由 | `agent:{id}` + `tool:{name}` | agent 60/min；单工具 30/min + burst | Redis |
| SSE 建流 | 用户并发 | 2 条/用户 | 内存（单 worker） |

- 熔断（mcp_id 维度，既有三态）：错误率 ≥50% 且样本 ≥5 → open（503 CIRCUIT_OPEN，降级文案可配）→ 冷却 10s → half_open 探测；
- 工具级超时：读类 10s、`search_knowledge_base` 30s、高危写 5s；
- 降级：熔断打开返回标准化降级提示；控制面不可达时 L2 fail-safe 拒绝、L1 与凭证注入按本地缓存继续（策略缓存 TTL 内）。

## 数据迁移 & 灰度策略

- **无存量数据迁移**：用户/会话/配额数据不动；令牌过渡依赖 access TTL（30 分钟）自然过期，旧格式令牌经网关验签失败 → 前端续期（refresh 体系未变）→ 换取新格式，无需脚本；
- **不设灰度放量与并行观察期**（评审确认）：终态直切，但保留三级紧急开关：
  1. `TRUST_GATEWAY_IDENTITY`（YiBot）：关 → 全部回退本地验签；
  2. 网关路由摘除（etcd 秒级生效）→ 前端回退直连地址；
  3. `mcp.gateway-auth.enabled`（mcp-servers）：调试期关闭来源校验的应急开关（生产默认开）。
- **发布安全序**（单窗口内顺序执行，第 4→5 步连续无观察期）：
  1. 三仓库代码合入 + 各自测试全绿；
  2. 控制面部署（生产配置）→ 一次性注册（6 工具 / 凭证 / agent-token）→ 网关路由全量注册；
  3. e2e 统一验收全绿（21 场景，curl 模拟前端）；
  4. Chatte base_url 切换网关；
  5. YiBot 删除执行（打 tag `pre-gateway-unify` 于删除前提交）。

## 风险点、降级、回滚方案

> 回滚总原则：任一环节异常均可独立回退，不需要整链路回滚。

| 风险 | 影响等级 | 降级方案 | 回滚方式 |
| ---- | -------- | -------- | -------- |
| 网关侧异常（插件/路由） | 高 | — | 摘除网关路由（etcd 秒级）+ Chatte 回退直连地址；YiBot 本地验签路径保留随时可用 |
| 身份识别异常（复核误杀） | 高 | 观察复核拒绝差值指标 | `TRUST_GATEWAY_IDENTITY=false` 全量回退本地验签（免发版） |
| 密钥 K 不一致/泄露 | 高 | 验签异常率告警 | 三处同源重新注入；泄露时轮换 K（旧令牌 30min 自然失效）+ 吊销 agent-token 重签 |
| MCP 通道异常 | 中 | 高危写 fail-safe 拒绝（安全侧失败） | YiBot mcp_gateway 网关通道配置回退（保留 git revert 到直连实现） |
| 删除后功能缺失暴露 | 中 | — | `git revert` 至 `pre-gateway-unify`（APISIX/Nacos 订阅随 revert 恢复） |
| Nacos 注册 IP 不可达 | 中 | 摘除+快速失败 | 显式配置注册 IP 后重启实例 |
| etcd 故障 | 低 | 控制面只读缓存 + 网关本地缓存兜底 | etcd 恢复后自动追平（既有语义） |
| 限流 Redis 故障 | 低 | fail-open 放行并告警（限流是保护性能力） | Redis 恢复自动回归 |

## 监控、日志、告警

- **链路**：traceId 贯穿（前端 X-Request-Id → 网关 trace_id → YiBot → MCP 审计）；网关访问日志含 upstream 指向实例（分流观测）；
- **关键指标**：MCP 调用成功率/耗时（按工具）、拒绝分类计数（鉴权/权限/限流/熔断）、复核层拒绝量（= 吊销生效量，网关放行-后端拒绝差值）、SSE 并发数/取消次数/首 token 延迟、健康实例数、鉴权验签异常率；
- **告警**：验签异常率突增（疑似密钥不一致/攻击）、凭证异常（解密失败/注入失败）、L2 fail-safe 拒绝突增（控制面故障信号）、etcd/Redis 连接故障、全部实例摘除；
- **审计查询**：按 traceId 检索全链路事件；哈希链定期校验任务。

## 测试方案

- **单元测试（TDD，红→绿先行）**：
  - mcp-servers：Dispatcher（注册表扫描/参数绑定/双返回类型归一）、Controller（凭证校验/错误码映射）；
  - 控制面：EtcdConfigStore（版本防旧覆新/watch/降级）、GatewayConfigSync（聚合/序列化/仅 status=1）、AgentToken 签发、Metering 幂等；
  - 数据面：auth 模式（身份头剥离注入/限流键维度）、ratelimit Redis 后端（脚本语义=memory 语义等价）、SSE 用户维度主键；
  - YiBot：签发格式（sub/scopes/密钥）、双源身份（采纳/复核/回退开关）、OBO 上下文透传、mcp_gateway 网关通道（报文/解析/错误映射）、SSE 端点（chunk 序列/取消幂等/配额拦截）；
- **集成测试（e2e_unified.sh，21 场景）**：对齐 specs 验收用例（MCP 13 项 + OBO 2 项 + 对话 4 项 + 清理回归 2 项）；
- **压测**：限流阈值验证（多并发打点确认 Redis 计数一致性与 429 精度）、SSE 并发上限、双实例分流均衡性；
- **对账/安全校验**：凭证零残留（调用后按凭证值全文检索日志与内存快照）、审计哈希链校验、删除完整性（`grep -r "APISIX\|nacos_subscriber\|instance_registry"` 归零）。

## CR评审检查清单（blocker / 建议项，直接用于PR评审）

🔴 阻断项（不满足不能合并）
- 凭证明文零残留：调用结束后日志/内存按凭证值全文检索零命中（凭证注入即焚语义）；
- 身份头防伪造：网关先剥离外部 `X-User-Id` 再注入；YiBot 仅在信任开关开启时采纳，且采纳后黑名单/禁用复核必须仍执行（不得裸信网关）；
- 密钥 K 三处同源验证通过（联调环境实际验签成功），.env/配置文件中无 K 明文入库（gitignore 核查）；
- L2 fail-safe 语义保留：控制面不可达/响应畸形一律拒绝，任何"超时放行"实现均为阻断；
- 策略下发防旧覆新：etcd txn 版本比对存在测试覆盖；
- 回滚路径可用：`TRUST_GATEWAY_IDENTITY` 开关、路由摘除、git tag revert 三路径至少演练其一；
- 删除完整性：`grep` 校验归零 + 三仓库既有测试全绿（pytest / mvnw ×2 / lua tests）+ 直连 8000 本地路径可用；
- 限流 Redis 脚本原子性（单脚本完成 refill+take，无读改写竞态）；
- 高危写零自动重试、读类重试白名单生效；
- SSE 流内容零改写（透传断言），取消幂等（上游仅一次有效取消）。

🟡 优化建议项（不阻塞合并，登记issue后续迭代）
- 熔断统计 Redis 共享化（多 worker 阈值精确化）；
- 云 KMS 接入替换 LocalDevKms；
- 控制面计量看板与网关侧配额拦截（DubheHub P2）；
- 计量上报增加批量聚合与重试队列；
- agent-token 自动轮换（当前手动签发+TTL）；
- e2e 场景纳入 Chatte 真实前端回归（当前 curl 模拟）。

## 上线步骤

1. **配置/脚本先行**：密钥 K 生成并注入三处 → 控制面生产配置（内网白名单/内部令牌/etcd）→ Flyway 迁移 → `register_prod_routes.sh` 评审；
2. **部署与注册**：控制面上线 → 6 工具注册 + 凭证托管 + agent-token 签发 → 网关路由全量注册 → Nacos 服务名确认（规范化 + IP 可达）；
3. **验收门禁**：`e2e_unified.sh` 21 场景全绿 + 三仓库测试全绿 + 删除前置检查（直连路径/开关演练）；
4. **切换**：Chatte base_url 切网关（无观察期）→ 即时观测核心指标（成功率/拒绝差值/验签异常率）；
5. **删除收尾**：打 tag `pre-gateway-unify` → 执行 YiBot 9 类删除 → README/docs 对齐 → 清理回归全绿。

## 方案备注

- 三仓库协同排期：W1（mcp-servers）与 W2/W3（DubheHub）可并行先行，W4-W7（YiBot）依赖 W1-W3 契约冻结，W8 联调收口（任务级拆解见 tasks.md）；
- DubheHub 仓库建议同步建立对应 openspec 变更做其内部追踪（本变更 tasks 已含其全部任务，双处追踪不冲突）；
- Chatte 前端改造清单（base_url/心跳忽略/终止事件）已交付前端团队作为外部依赖项，不阻塞本变更验收；
- 熔断/限流阈值为联调基线值，上线后按实际流量回归调优（配置热更新，无需重启）。

