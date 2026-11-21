# 开发任务清单

> 基于 unify-gateway 的 Proposal / Specs(×5) / Design 评审结论生成。
> **TDD 强制纪律**：每个实现类任务先写失败测试并确认失败原因正确（实现不存在），再最小实现转绿，再重构；禁止无失败测试的实现代码。任务完成即勾选。

## 任务列表

| 序号 | 任务描述 | 关联spec | 优先级 | 预估工时 | 交付物 | 依赖任务 |
| ---- | -------- | -------- | ------ | -------- | ------ | -------- |
| 1 ✅ | mcp-servers：GatewayToolDispatcher（测试先行→实现）：@McpTool 注册表扫描、按参数名绑定 params、String/CallToolResult 双返回归一化 | gateway-mcp-tools | P0 | 1d | Dispatcher + 单测 | — |
| 2 ✅ | mcp-servers：GatewayMcpController（测试先行→实现）：X-MCP-Token 校验（fail-safe）、JSON-RPC 解析分发、错误码映射（401/-32601/-32602/-32603） | gateway-mcp-tools | P0 | 1d | Controller + 单测 | 1 |
| 3 ✅ | mcp-servers：actuator 探活依赖 + 服务名规范化（U+2011→标准连字符）+ `mcp.gateway-auth` 配置 + `mvnw test` 回归 | gateway-discovery | P0 | 0.5d | 配置变更 + 全绿基线 | 1,2 |
| 4 ✅ | 控制面：Flyway V2 迁移（t_agent_token_audit / t_metering_report）+ EtcdConfigStore（测试先行→实现：jetcd txn 防旧覆新、watch、etcd 不可用只读降级） | gateway-mcp-tools | P0 | 1.5d | 迁移脚本 + 类 + 单测 | — |
| 5 ✅ | 控制面：GatewayConfigSyncService（测试先行→实现：按 mcpId 聚合 t_mcp_tool、仅 status=1、序列化网关格式、推新键 `/agent_gateway/policy/{mcpId}`） | gateway-mcp-tools | P0 | 1d | Service + 单测 | 4 |
| 6 ✅ | 控制面：AgentTokenController（测试先行→实现：HS256/K 签发、审计留痕）+ MeteringController（幂等 upsert） | gateway-identity | P0 | 1d | 两 Controller + 单测 | 4 |
| 7 ✅ | 控制面：生产配置（internal.access 白名单/令牌、jwt.secret=K、etcd 启用）+ `./mvnw test` 全绿回归 | gateway-mcp-tools | P0 | 0.5d | 配置 + 全绿基线 | 4,5,6 |
| 8 ✅ | 数据面：gov_ratelimit Redis 后端（测试先行→实现：lua 原子 refill+take、与 memory 语义等价断言、backend 配置切换） | gateway-mcp-tools | P0 | 1.5d | Redis 后端 + 单测 | — |
| 9 ✅ | 数据面：插件壳 auth 模式（测试先行→实现：鉴权→限流（user:{sub} 键）→剥离外部 X-User-Id→注入身份头→透传） | gateway-identity | P0 | 1d | 插件模式 + 单测 | 8 |
| 10 ✅ | 数据面：SSE 并发保护用户维度主键改造 + 单测；config.yaml 增加 discovery.nacos | gateway-chat-stream / gateway-discovery | P1 | 0.5d | 改造 + 单测 + 配置 | — |
| 11 ✅ | 数据面：register_prod_routes.sh（5 组路由，含 discovery upstream/checks/proxy-rewrite/插件生产参数）+ `lua tests/run.lua` 回归 | gateway-mcp-tools | P0 | 1d | 路由脚本 + 全绿基线 | 8,9,10 |
| 12 ✅ | YiBot：security.py 签发对齐（测试先行→实现：+sub/+scopes、build_user_scopes、密钥 K；登录响应结构不变断言；refresh 不动断言） | access-auth | P0 | 1d | 实现 + 单测 | 6（契约） |
| 13 ✅ | YiBot：deps/auth.py 双源身份（测试先行→实现：身份头采纳+黑名单/禁用复核、TRUST_GATEWAY_IDENTITY 开关回退、本地验签路径保留） | access-auth | P0 | 1d | 实现 + 单测 | 12 |
| 14 | YiBot：OBO 上下文透传（测试先行→实现：请求入口保存 Authorization 至 contextvar，mcp 调用取出） | gateway-identity | P0 | 0.5d | 实现 + 单测 | 13 |
| 15 ✅ | YiBot：mcp_gateway 网关通道（测试先行→实现：call_tool 组包/解析 content+structuredContent/错误映射话术；list_tools→capability/list TTL 缓存） | gateway-mcp-tools | P0 | 1.5d | 通道实现 + 单测 | 1,14 |
| 16 ✅ | YiBot：删除 nacos_subscriber / instance_registry / gateway 实例选择与重试熔断逻辑；离线自测脚本改写；pytest 回归 | gateway-discovery | P0 | 1d | 删除 + 测试调整 | 15 |
| 17 ✅ | YiBot：openai_compat SSE 端点（测试先行→实现：messages→question 映射、astream→chunk 序列+[DONE]、X-Request-Id 跟踪、cancel 幂等取消 asyncio 任务、配额前置拦截不进图） | gateway-chat-stream | P0 | 2d | 端点 + 单测 | 13 |
| 18 ✅ | YiBot：Token 计量可选上报（测试先行→实现：本地入账后 HTTP 上报控制面，失败不阻断） | gateway-identity | P1 | 0.5d | 上报客户端 + 单测 | 6,17 |
| 19 ✅ | YiBot：9 类删除执行（deploy/ 整目录、apisix_admin_setup.py、CORS 中间件、APISIX_*/NACOS_* env 段、相关测试）+ README/docs 对齐 + check_layering + grep 归零 + pytest 全绿 | 全部（清理） | P0 | 1d | 删除清单勾验 + 全绿 | 15,16,17,18 |
| 20 | 部署与注册：控制面部署 + Flyway 执行 + 6 工具元数据注册 + 凭证托管 + agent-token 签发 + 网关路由注册 + Nacos 服务名/IP 前置检查 | gateway-mcp-tools | P0 | 1d | 注册产物 + 检查记录 | 3,7,11 |
| 21 | e2e_unified.sh 编写与执行（21 场景：MCP 13 + OBO 2 + 对话 4 + 清理回归 2），失败修复至全绿 | 全部 | P0 | 1.5d | 脚本 + 全绿记录 | 19,20 |
| 22 | 发布切换执行（按 design 上线步骤 1-5）：tag `pre-gateway-unify` → Chatte base_url 切换（无观察期）→ 核心指标观测 → 删除收尾确认 | 全部（发布） | P0 | 0.5d | 发布记录 | 21 |

### 任务细分说明

- 任务1/2（mcp-servers，TDD）：
  - 要点：注册表以 `@McpTool.name` 属性优先于方法名；Jackson 按参数名绑定需确认编译保留参数名；归一化结果固定字段 `content`/`structuredContent`（YiBot 解析兼容）；token 配置 enabled=true 且空值 → 全拒（fail-safe）
  - 自测要点：`mvnw test` 新增用例全绿；手动 curl 网关直连端点（无 token 401 / 带-token 分发成功）
- 任务4/5/6（控制面，TDD）：
  - 要点：EtcdConfigStore 用 `@Primary` 条件装配（dubhehub.etcd.enabled）；etcd 测试用 testcontainers 或接口桩（无法起容器时桩 + 集成环境补验）；Sync 只推新键不动既有全量键；签发密钥 K 从配置读取不落日志
  - 自测要点：`./mvnw test` 全绿；防旧覆新用例（旧版本事件被拒）
- 任务8/9/10（数据面，TDD）：
  - 要点：Redis 后端与 memory 后端跑同一组语义用例（等价性）；auth 模式身份头剥离在注入之前（防伪造顺序）；Redis 故障 fail-open 放行并告警
  - 自测要点：`lua tests/run.lua` 既有 76 用例零回归 + 新增用例全绿
- 任务12/13/14（YiBot 鉴权，TDD）：
  - 要点：登录响应结构字节级不变断言（前端无感）；复核在采纳路径必须仍执行（黑名单+禁用）；开关关闭走全量本地验签；旧格式令牌验签失败→续期恢复用例
  - 自测要点：pytest 全绿；e2e 手动：登出后网关过、后端拒
- 任务15/16（MCP 通道，TDD）：
  - 要点：网关 403 SCOPE_MISS 映射业务话术；list_tools 失败降级空列表不阻塞启动；删除后 `from tools.mcp_gateway import nacos_subscriber` 必须 ImportError
  - 自测要点：离线自测脚本（mock 网关响应）通过；pytest 回归
- 任务17（SSE 端点，TDD）：
  - 要点：配额拦截在进图之前（超限零 LLM 调用断言）；取消幂等（重复 cancel 成功、任务仅取消一次）；chunk 格式对齐 OpenAI（object=chat.completion.chunk）
  - 自测要点：pytest + 手动 curl -N 流式验证
- 任务19（删除）：
  - 要点：严格按 proposal 9 类清单；`grep -rn "APISIX\|nacos_subscriber\|instance_registry" --include="*.py" --include="*.yaml" --include="*.yml"` 归零（文档存档除外）；直连 8000 本地路径回归
- 任务21（e2e）：场景与 specs 验收用例一一对应（编号可追溯）；凭证零残留用全文检索断言

## 单元测试要求

- 必须覆盖的场景：正向（合法调用全链路）、分支（OBO/服务模式/开关回退/直连兜底/慢首token）、异常（401/403 全错误码、fail-safe、限流熔断）、幂等（cancel、计量上报、重复取消）、边界（空 token 配置、参数缺失、etcd/Redis 故障）
- Mock 依赖方式：mcp-servers 纯 Mock（沿用既有风格）；控制面 etcd 用接口桩/testcontainers；数据面时钟/RNG/HTTP/Redis 客户端一律注入（沿用既有 runner 约定）；YiBot 用 fakeredis + httpx MockTransport（沿用既有测试基建）

## 预检查清单（提CR前自检）

- [ ] CI/测试全绿：pytest / mvnw（mcp-servers）/ mvnw + lua tests（DubheHub）
- [ ] 单元测试补充完成（每个实现任务的红→绿可追溯）
- [ ] 日志、埋点、异常处理补齐（拒绝/凭证异常/降级事件）
- [ ] 配置、限流、告警配置同步（design 规则基线表核对）
- [ ] 数据库变更脚本单独评审（Flyway V2）
- [ ] design §CR 阻断清单 10 项逐项自检通过

## 上线准备清单

- [ ] 数据库脚本评审（Flyway V2 两表）
- [ ] 配置变更提交（密钥 K 三处注入、内网白名单、网关生产配置）
- [ ] 回滚脚本/开关准备（TRUST_GATEWAY_IDENTITY、路由摘除预案、tag `pre-gateway-unify`）
- [ ] 告警规则配置（验签异常率/凭证异常/L2 fail-safe/实例摘除）
- [ ] 测试回归完成（e2e 21 场景全绿记录）

## 任务备注

- 并行排期：任务 1-3（mcp-servers）∥ 4-11（DubheHub）可同时启动；任务 12+（YiBot）依赖任务 1/6/9 契约冻结；任务 20-22 串行收口；
- 每任务单 PR（粒度已按此拆分），PR 描述关联任务号与 spec；
- Chatte 前端改造为外部依赖（base_url/心跳/终止事件），不阻塞本清单验收（任务 21 curl 模拟）；
- DubheHub 仓库内建议同步建 openspec 变更追踪任务 4-11/20（双处追踪，任务内容以本清单为准）。
