# YiBot 平台技术架构文档

> 医疗场景多 Agent 智能问诊平台 —— 三端协同架构
> **Chatte 前端（React）· APISIX 网关 · YiBot 后端（FastAPI + LangGraph）· MCP Tool Server（Spring AI）**
> 文档基线：2026-11-02（生产化改造 `prod-arch-refactor` 已合入：JWT 双令牌 / APISIX 流量治理 / LLM 配额 / 四层归位 / TDD 106 测试）

---

## 目录

1. [平台总览](#1-平台总览)
2. [YiBot 后端：多 Agent 编排核心](#2-yibot-后端多-agent-编排核心)
3. [Chatte 前端](#3-chatte-前端)
4. [MCP Tool Server（Java）](#4-mcp-tool-serverjava)
5. [核心数据流](#5-核心数据流)
6. [核心亮点](#6-核心亮点)
7. [已知限制与风险](#7-已知限制与风险)
8. [未来探索方向](#8-未来探索方向)
9. [部署与配置](#9-部署与配置)

---

## 1. 平台总览

### 1.1 系统拓扑

```
                        ┌─────────────────────────────┐
                        │      Chatte 前端 :5173       │
                        │  React 19 + TS + Vite 8      │
                        │  authFetch 注入 Bearer        │
                        │  401 单飞续期 + 请求重放       │
                        └──────┬───────────────┬──────┘
        /chat/* /user/*(Bearer)│               │  /rag/admin/doc/*
              (JSON, SSE 预留) │               │  (JSON, Vite 代理)
                               ▼               ▼
              ┌────────────────────────────┐   ┌───────────────────────────────┐
              │  APISIX 网关 :9080（唯一入口）│   │   MCP Tool Server :8090 (Java) │
              │  limit-concurrency/limit-req │   │  Spring Boot + Spring AI MCP   │
              │  limit-count(redis)/breaker  │   │  ┌─ MCP 工具(权益/门店/天气/KB) │
              │  cors 白名单（8000 不外露）   │   │  ├─ 知识库权威源管道           │
              └──────────────┬───────────────┘   │  │  (kb_doc → MQ → 双索引)     │
                             │                   │  └─ 文档管理后台 REST           │
                             ▼                   │                                 │
              ┌──────────────────────────────┐   │                                 │
              │      YiBot 后端 :8000        │◄──┴───── MCP 调用（进程级网关）─────┐
              │  FastAPI + LangGraph 编排    │        Nacos 订阅/熔断/LB/工具收敛   │
              │  Supervisor + 4 子 Agent     │                                      │
              │  JWT 双令牌 / Token 配额      │                                      │
              │  分层记忆 / 双层安全 / 状态机  │                                      │
              └───────┬────────────┬───────┘                                      │
                      │            │                                               │
         ┌────────────┘            │  ┌──────────┐  ┌──────────┐  ┌──────────┐    │
         │ LangGraph Checkpointer  │  │          │  │          │  │          │    │
         ▼                         ▼  ▼          ▼  ▼          ▼  ▼          ▼    │
   ┌─────────┐  ┌─────────────────────┐  ┌─────────┐  ┌──────────┐  ┌──────────┐  │ │
   │ MySQL   │  │ Redis               │  │ Nacos   │  │ RocketMQ │  │ Qdrant   │  │ │
   │ :3306   │  │ :6379               │  │ :8848   │  │ :8081    │  │ :6333    │  │ │
   │ chatte  │  │ 会话/令牌白名单黑名单 │  │ 服务发现 │  │ proxy    │  │ 向量库    │  │ │
   │ 库      │  │ /配额/网关计数        │  │         │  │ 文档事件  │  │ 1024维   │  │ │
   └─────────┘  └─────────────────────┘  └─────────┘  └──────────┘  └──────────┘  │ │
        ▲                                                                        │ │
        └────────────── kb_doc 权威源表（两服务共用 chatte 库）─────────────────────┘─┘
```

### 1.2 三端职责

| 端 | 技术栈 | 职责 |
|---|---|---|
| **Chatte 前端** | React 19 / TypeScript / Vite 8 / react-router 7 | 问诊对话交互、会话列表/回放、JWT 登录（双令牌管理、401 单飞续期）、知识库文档管理界面（Admin 页直连 MCP Server） |
| **APISIX 网关** | APISIX 3.x（standalone 或 etcd 模式）| 唯一对外入口：分层限流（并发/速率/IP 计数-Redis 共享）、熔断半开、CORS 白名单收敛；后端 8000 不外露 |
| **YiBot 后端** | Python 3.13 / FastAPI / LangGraph / LangChain | 多 Agent 编排核心：意图路由、症状采集、分诊、科普、权益预约状态机；JWT 双令牌鉴权、LLM Token 配额、trace_id 全链路日志；图状态持久化、业务会话管理 |
| **MCP Tool Server** | Java / Spring Boot / Spring AI MCP / langchain4j / RocketMQ 5 / Qdrant | 对外暴露 6 个 MCP 工具（权益/门店/天气/知识库检索）；知识库权威源管道（文档 → MQ → 向量+BM25 双索引）；文档管理后台 |

### 1.3 基础设施依赖

| 组件 | 端口 | 用途 |
|---|---|---|
| MySQL 8（`chatte` 库） | 3306 | `user` / `session` / `session_message`（YiBot）；`kb_doc` 权威源 + `checkpoints`（LangGraph） |
| Redis | 6379 | 会话缓存（15min 滑动）+ **令牌白名单/黑名单（auth:refresh:{jti} / auth:deny:{jti}）+ LLM 配额计数（quota:llm:{uid}:{date}）+ 网关 limit-count 共享计数** |
| Nacos | 8848 | MCP Server 服务发现（订阅式、健康实例、熔断/LB） |
| **APISIX + etcd** | **9080 / 2379** | **唯一入口网关：限流/熔断/CORS（配置见 `deploy/`，etcd 模式经 `scripts/apisix_admin_setup.py` 注入）** |
| RocketMQ 5 (gRPC Proxy) | 8081 | 知识库文档变更事件（topic：`doc_chunk_vector_topic`，tag 区分事件类型） |
| Qdrant | 6333 | 向量库（collection：`doc_rag_collection`，1024 维） |
| DashScope | — | 对话 LLM（OpenAI 兼容，经 `config/settings.py` 集中配置，模型用稳定别名）+ 向量 `text-embedding-v3`（两服务各自接入） |


---

## 2. YiBot 后端：多 Agent 编排核心

### 2.1 编排图（LangGraph StateGraph）

```
                          ┌────────────┐
                 user ──▶ │ supervisor │ LLM 结构化路由 + 关键词前置保证
                          └─────┬──────┘
        ┌───────────┬───────────┼───────────┬───────────────┐
        ▼           ▼           ▼           ▼               ▼
  ┌──────────┐ ┌─────────┐ ┌─────────┐ ┌───────────┐ ┌────────────┐
  │ symptom  │ │ triage  │ │education│ │  rights   │ │ chit_chat / │
  │ 症状采集  │ │ 分级分诊 │ │ 健康科普 │ │ 权益预约   │ │ search(未挂)│
  │ 多轮追问  │ │ P0~P3   │ │ MCP检索 │ │ 7阶段状态机│ │            │
  └────┬─────┘ └────┬────┘ └────┬────┘ └─────┬─────┘ └────────────┘
       └────────────┴─────┬────┴─────────────┘
                           ▼
                  ┌─────────────────┐
                  │ safety_guardian │ 最后一道防线（幻觉术语纠偏/紧急话术兜底）
                  └─────────────────┘
```

- **Supervisor 硬路由保证**（`orchestration/supervisor.py`）：关键词命中（急症/预约/科普等）直接指定 `next_agent`，LLM 仅在模糊意图时结构化决策——纯模型路由的漏判率被工程手段兜住。
- **双层安全**（`orchestration/struct/safety.py`）：正则黑名单/急症关键词前置拦截（快、确定）+ LLM 结构化判定兜底（慢、泛化），`need_emergency` 贯穿全图，任何节点可触发紧急话术。
- **分层记忆**（`orchestration/struct/memory.py`）：
  - S1 全局：15 轮滑窗 + 超窗折叠为摘要，防止长会话 token 爆炸；
  - S2 私有：`rights_memory` 镜像用户权益（列表/校验/锁定），跨轮预约流程中权益信息不丢失、不重复查询。
- **跨请求 7 阶段预约状态机**（`orchestration/sub_agent/rights_agent.py` + checkpointer）：
  `selecting_right → confirming_right → choosing_store → filling_info → submitting → submitted → appointing_success`，每阶段用户确认后推进，非法跳转被拒；下单成功进入 `submitted` 后跨请求等待机构确认。
- **模型供给**（`orchestration/model_provider.py`）：懒代理消除模块级单例，`set_model()` 注入 mock 支撑单测；**12 个 Prompt 集中管理**（`orchestration/prompts/`，逐字版本化，医疗审计快照基础）。

### 2.2 类型与契约

- **8 个 Pydantic Schema**（`orchestration/struct/schemas.py`）：`AgentDecision` / `EmergencyCheck` / `SymptomSummary` / `TriageResult` / `EducationDraft` / `AppointmentInfo` / `ChatResponse` / `SessionBrief`——所有 LLM 输出走结构化解析，解析失败自动降级纯文本，接口层永不裸奔。

### 2.3 双链路会话持久化

```
LangGraph 图执行 ──▶ AIOMySQLSaver(checkpoints 表)   # 图状态/记忆/预约阶段，跨请求恢复
       │
       └──────▶ Redis 15min 滑动缓存（data/session_manager.py · redis.asyncio 全异步）
                     └──▶ 受控后台线程池落 MySQL(session / session_message)
                          # 在途上限 1000 + 失败 ERROR 日志（禁止静默丢消息）
```

两条链路解耦：图恢复不依赖业务表；业务回放不解析图状态。前端会话列表/历史接口（`/chat/session/*`）读业务链路，**会话回放/关闭带属主校验**（非本人 404，数据隔离）。

### 2.4 MCP 客户端网关（`tools/mcp_gateway/`，进程级）

原 per-call「Nacos 发现 → 建连」已升级为进程级网关（`tools/mcp.py` 保留为兼容门面，既有调用方零改动）：

| 模块 | 职责 |
|---|---|
| `nacos_subscriber` | **订阅式服务发现**：后台协程周期拉取（v1/v2 兼容、鉴权 token 缓存），diff 通知实例上下线；拉取失败保留旧快照不清空 |
| `instance_registry` | 实例注册表 + 熔断（closed→open 连续 N 失败→half_open 冷却探测恢复）+ 负载均衡三策略（round_robin / random / least_conn 在途计数） |
| `tool_registry` | 工具收敛：跨实例聚合去重、TTL 缓存、实例集变化即失效、动态生成 Pydantic 参数模型 |
| `client` | SSE→Streamable HTTP 降级建连、SpringAI `structuredContent` 兼容 patch |
| `gateway` | 调用链：本地参数校验 fail-fast → LB 选实例 → callTool → 失败换实例重试（`MCP_CALL_RETRIES`）→ 成败上报驱动熔断；`stats()` 全链路观测 |

关键决策（离线自测 `scripts/test_mcp_gateway_offline.py` 14 项断言验证）：变更判定以注册表差集为准（防冷启动首次 diff 误清缓存）；半开实例优先探测（防熔断滞留 half_open）；异常分层（ToolNotFound / Validation / NoInstance / CallError，调用方可按类型降级）；lifespan 显式 start/stop + 懒启动兜底。

本地兜底：`tools/mcp_tool.py`（FastMCP 天气工具，AMAP_KEY 走环境变量注入）在 Nacos 不可用时以 stdio 起本地工具，开发环境零依赖。

### 2.5 四层架构与依赖方向（静态检查强制）

```
api（接入） → orchestration（编排） → model / tools（模型/工具） → data（数据）
                 core / config（横切：安全/配额/日志/配置）被各层引用、零反向依赖
```

- 分层落位：`agent/→orchestration/`、`llm/→model/`、`database/+manager/+rag/→data/`（纯平移零逻辑改动，git 历史可追溯）；
- `scripts/check_layering.py` 静态检查反向/跨层引用，当前全绿（可挂 CI）；
- 装配：`main.py` lifespan 统一构造 graph / redis / checkpointer / 计量 worker / MCP 网关挂 `app.state`，模块级单例全部消除（`set_model()` 可注入 mock）。

### 2.6 生产化横切能力（core/ + config/ + deploy/）

| 能力 | 位置 | 要点 |
|---|---|---|
| JWT 双令牌鉴权 | `core/security.py` + `api/deps/auth.py` + `api/routes/auth.py` | 双密钥分离；校验链 签名→exp→type→黑名单→禁用复核；refresh Redis `GETDEL` 原子轮换（单次有效）；登出即刻吊销；登录即注册（bcrypt，存量明文不停机迁移）；Redis 白名单写失败降级 access-only；`AUTH_ENABLED` 止血开关 + query 过渡期兼容通道（带告警） |
| APISIX 流量治理 | `deploy/`（standalone）+ `scripts/apisix_admin_setup.py`（etcd 模式注入） | `/chat/agent` 并发+速率+熔断（3 败→503 快速失败→10s 半开）；登录 20 次/分/IP（Redis 跨实例共享计数）；CORS 白名单收敛；SSE 参数预置；演练实录见 `deploy/DRILL.md` |
| LLM Token 配额 | `core/quota.py` + `model/callbacks/token_meter.py` | 全局回调一处覆盖全部调用点；跨事件循环安全（线程回调经队列 + 常驻 worker，e2e 发现并修复）；超限**进图前拦截**（429 业务码，编排零调用）；按用户按日 Redis 计数 TTL 48h；`QUOTA_ENFORCE` 观察模式 |
| 全链路可观测 | `core/logging.py` + `api/responses.py` | JSON 结构化日志 + trace_id（contextvar 贯穿请求→编排→模型→数据，纯 ASGI 中间件透传 `X-Request-Id`）；敏感字段自动脱敏；统一响应 `{code,msg,data,trace_id}`；业务码段化（40101~40105 / 42901 / 50000）；全局异常兜底不泄堆栈 |
| 集中配置 | `config/settings.py` | pydantic-settings 单一来源，30+ 环境变量同名兼容（`JWT_SECRET`/`JWT_REFRESH_SECRET`/`LLM_DAILY_TOKEN_QUOTA` 等） |
| 数据迁移 | `alembic/` + `scripts/migrate_*.py` | 001 mobile 唯一索引（前置去重脚本，软标记可逆）；002 删明文列备而不发；每日清尾扫描告警 |

---

## 3. Chatte 前端

> 独立仓库部署：`/Users/jizuz/WorkSpace/FRONT/Chatte`（本仓库 YiBot 仅后端）

### 3.1 技术栈与结构

React 19 + TypeScript + Vite 8 + react-router-dom 7 + lucide-react（图标），oxlint 检查。无状态管理库、无 UI 组件库——约 1500 行核心代码，全部 `useState`/`useRef`/`useCallback` 原生 Hooks。

```
src/
├── api/            # 5 个领域 API 模块（chat/session/user/message/knowledge）
│   └── chat.ts     # fetchChatReply(一次性) + streamChatReply(SSE 流式)
├── components/     # ChatWindow(对话窗) ConversationList(会话列表)
│                   # LoginModal(登录) Header KnowledgeBaseModal UploadDocModal
├── pages/          # AdminDocListPage（知识库文档管理页）
├── hooks/useAuth.ts# 登录态：JWT 双令牌（走 /user/login，启动静默续期恢复）
├── config/index.ts # 双后端寻址（见 3.4）+ api.user 四鉴权端点
└── App.tsx         # 顶层状态编排：消息/会话/流式中断/历史加载
```

> `src/api/` 新增三模块：`http.ts`（**authFetch**：Bearer 注入 / 401 单飞续期 / 重放一次 / 失败登出，手测 3 场景 + TSC 零错误）、`tokenStore.ts`（access 内存 + refresh 持久化 `chatte-refresh` + 旧键清理）、`auth.ts`（login/refresh/logout/fetchQuota）。原伪登录 `api/user.ts` 已删除。

### 3.2 会话双轨模型（App.tsx）

前端将消息归属分为两条轨道，避免"实时消息闪烁/丢失"与"历史回放"互相干扰：

- **实时会话**（`liveSessionIdsRef` 集合）：本次运行期间聊过的会话，切回时直接用本地内存消息，**不查数据库**；
- **历史会话**：首次切换时 `fetchSessionHistory` 从后端业务库回放（`userContent`/`agentContent` 成对展开）。

新会话采用**临时 ID 迁移**策略：先本地 `local-session-{ts}` 保证消息有稳定归属 → 首条消息经 `/chat/message/save` 换取服务端 `session_id` → 本地消息整体迁移到服务端 ID 并选中。登出时仅关闭本次新建会话、`AbortController` 中断进行中的流式回复。

### 3.3 SSE 流式已就绪（领先后端一步）

`api/chat.ts` 的 `streamChatReply` 已完整实现流式消费，当前后端 `/chat/agent` 返回一次性 JSON 时**自动降级**整体解析：

- 请求带 `Accept: text/event-stream`，按 `\n\n` 切分 SSE 事件（兼容 `\r\n` 跨块截断）；
- 负载解析兼容 **OpenAI 风格**（`choices[].delta.content`）与**自定义风格**（`{content, need_emergency, active_agent}`）；
- `[DONE]`/`DONE` 结束标记；`AbortSignal` 支持登出中断；
- 增量经 `onDelta` 回调实时填充气泡，`ChatWindow` 已有"对方正在回复…"占位与流式气泡渲染。

→ 后端补齐流式接口即可无缝点亮（见 [§8.1](#81-流式体验闭环优先级最高)）。

### 3.4 双后端寻址（config/index.ts）

| 地址 | 目标 | 用途 |
|---|---|---|
| `VITE_API_BASE_URL` | APISIX 网关 `:9080`（网关上线前可直连 YiBot `:8000`） | `/chat/*`、`/user/*`（问诊、会话、鉴权，均带 Bearer） |
| `VITE_RAG_API_BASE_URL` | MCP Server `:8090` | `/rag/admin/doc/*`（知识库文档管理，Admin 页直连 Java 服务） |

开发环境 RAG 地址为空串走 Vite 代理（`/rag → 127.0.0.1:8090`）规避跨域；生产直连。切流/回退：改此环境变量即可（网关可整体摘除回直连 8000）。

### 3.5 JWT 登录（登录即注册 + 双令牌）

- `useAuth.login` → `POST /user/login`（响应无任何密码字段）：不存在自动注册、存在即校验，错误统一「手机号或密码错误」不区分存在性（防撞库）；
- 令牌管理：**access 仅驻内存**（XSS 面最小），**refresh 持久化** `localStorage["chatte-refresh"]`（单用途轮换，窃取窗口极小）；用户展示信息缓存 `chatte-user`；
- 启动静默恢复：页面刷新凭 refresh 续期，不打扰用户；401 由 `authFetch` 单飞续期 + 重放原请求；续期失败清理态跳登录；
- 登出：调 `POST /user/logout` 服务端吊销（access 拉黑 + refresh 删除），并清理 `chatte-refresh` / `chatte-user` / 历史遗留键 `chatte-auth`（明文密码残留治理）。


---

## 4. MCP Tool Server（Java）

> 独立仓库：`/Users/jizuz/WorkSpace/JAVA/work/mcp-servers`（Spring Boot + Spring AI MCP，端口 8090）
> 双角色：**MCP 工具提供方**（YiBot 消费）+ **知识库权威源管道 & 管理后台**（前端 Admin 页消费）

### 4.1 对外 MCP 工具（6 个）

| 工具 | 类 | 说明 |
|---|---|---|
| `get_right_list` | RightTool | 查用户权益列表（当前 mock 数据，返回 `UserRightDTO` 结构化内容） |
| `valid_right` | RightTool | 权益有效性/库存校验（mock，恒 true） |
| `appoint_service` | RightTool | 提交预约（mock，打印后直接返回"预约成功"，**无落库、无回传通道**） |
| `get_nearby_stores` | LocationMapTool | 附近门店查询 |
| `queryWeather` | WeatherTool | 天气查询（wttr.in） |
| `search_knowledge_base` | RagTool | **知识库多路召回**：向量(Qdrant top10) + BM25(top10) → **RRF 融合（k=60）** → topK≤5，支持六大健康分组过滤（cardio/resp/ped/endo/women/common_living）；声明 `readOnly/idempotent` 注解；任一路失败自动降级另一路 |

### 4.2 知识库权威源管道（核心亮点）

```
管理后台 REST                 权威源（唯一事实）              事件驱动双索引
──────────────               ─────────────────              ──────────────────────────────
/rag/admin/doc/upload ──┐
/rag/admin/doc/crawl    ├─▶ DocumentParseManager ─┐
/rag/admin/doc/add     ─┘   (文件/网页/粘贴解析)    │
                                                ▼
/rag/admin/doc/update ──▶ KbDocService（唯一写入口）
                          ① 先落 MySQL kb_doc（分块 500/重叠 100，docId=UUID，md5 存档）
                          ② 服务端判定事件类型：md5/标题/分组任一变化才发 UPDATE（无变化不广播）
                          ③ 发 RocketMQ 事件（ADD/UPDATE/DELETE）
                          ✚ 上传场景 MQ 失败 → 回滚落库（调用方可安全重传）
                          ✚ 更新场景 MQ 失败 → 不回滚，等每日重建兜底收敛（权威源已最新）
                                                │
                              topic: doc_chunk_vector_topic（tag 区分事件）
                                                ▼
                     ┌──────────────────────────┴──────────────────────────┐
                     ▼ RagDocChangeConsumer（事件→索引同步）                ▼ DocVectorQdrantConsumer
                     · 幂等：msg_id 去重(上限10w) + 消息md5                 · 内存缓冲队列 + 批量刷盘
                       与权威源二次比对（乱序/过期消息跳过）                  (batch 20 / 1s)
                     · 失败重试 3 次 → 死信告警                              · DashScope text-embedding-v3
                     ▼                                                     · 1024 维写 Qdrant
              Qdrant 向量索引 + 本地 BM25 索引（KbDocIndexManager）          · Qdrant 不可用仅告警不阻断启动
                     ▲
                     └── 兜底：每日 03:00 BM25 从权威源全量重建
                         每周日 04:30 Qdrant 清空重灌（开关控制）
```

**设计要点**：

- **权威源单一写入口**：业务层无权指定事件类型，"内容没变也广播重建"在结构上不可能发生；
- **写路径分级容错**：新增走强一致（MQ 失败回滚），更新走最终一致（权威源已新、索引由定时任务收敛）——按业务风险选择一致性强度；
- **检索即融合**：`search_knowledge_base` 不依赖单一索引，向量与 BM25 互为降级备份，RRF 融合后输出 `hitFrom`（向量/关键词/向量+关键词）可解释来源。

### 4.3 文档管理后台（/rag/admin/doc/*）

分页列表（分组/状态/关键词筛选）、详情回显（分块拼全篇）、文件上传、网页 URL 抓取、粘贴新增、编辑（服务端 md5 判变化）、**软删除/恢复**（恢复重发 ADD 重建双索引）、手动触发 BM25 全量重建。Chatte 前端 `AdminDocListPage` 直连本组接口——**文档管理不经过 YiBot 后端**，管理面与对话面天然隔离。

### 4.4 服务注册（NacosDelayedRegister）

关闭 Spring Cloud 自动注册，`ApplicationReadyEvent` 后延迟 2 秒手动 `registry.register()`：规避 Nacos Client STARTING 时序 BUG，并强制覆盖注册端口（杜绝 `port=0` 注册）。YiBot 侧按健康实例过滤 + 随机负载消费。


---

## 5. 核心数据流

### 5.1 问诊主链路（一次提问的完整旅程）

```
用户输入
  → Chatte authFetch（GET /chat/agent?question&session_id + Authorization: Bearer）
  → APISIX :9080（并发/速率限流 → 熔断检查 → CORS）→ YiBot :8000
  → TraceId 中间件（生成/透传 trace_id，贯穿全部日志）
  → get_current_user（签名→exp→type→黑名单→禁用复核，身份取令牌 uid）
  → 配额前置检查（超限 429 业务码+话术，不进图）
  → LangGraph.ainvoke（recursion_limit 兜底；checkpointer 以 user-{uid}-{sid} 恢复图状态）
  → supervisor：关键词硬路由 / LLM 结构化路由 → 子 Agent
      · symptom：多轮采集 → SymptomSummary
      · triage：分级 P0~P3 → need_emergency
      · education：调 MCP search_knowledge_base（进程级网关：本地校验→LB→熔断重试）
                   → 不可用降级本地 RAG（Chroma+BM25）→ 无覆盖安全转诊
      · rights：7 阶段状态机 + get_right_list/valid_right/appoint_service
  → safety_guardian 兜底 → 响应（reply + need_emergency + active_agent + trace_id）
  → 全局 TokenMeter 回调异步入账（按用户按日）；剩余量低随回复预警
  → 双链路落库（checkpoints / Redis→受控线程池→MySQL）
  → 前端解析渲染；401 时单飞续期并重放
```

### 5.2 知识入库链路（Admin 页 → 检索可命中）

```
AdminDocListPage 上传/粘贴/抓取
  → MCP Server /rag/admin/doc/* → KbDocService 权威源落库（kb_doc 分块+md5）
  → RocketMQ 事件 → RagDocChangeConsumer（幂等+二次比对）
  → 双索引：Qdrant 向量（异步批量 embedding）+ 本地 BM25
  → education Agent 下一轮 search_knowledge_base 即可召回（RRF 融合）
```

### 5.3 会话回放链路

```
用户切换历史会话 → 前端判定非实时会话
  → GET /chat/session/history（Bearer）→ 属主校验（非本人 404）
  → data/session_manager（threadpool 读 MySQL session_message 回放）
  → userContent/agentContent 成对渲染
```

---

## 6. 核心亮点

跨三端提炼，均有代码出处：

| # | 亮点 | 出处 | 一句话价值 |
|---|---|---|---|
| 1 | **Supervisor 硬路由保证** | `orchestration/supervisor.py` | 关键词命中直接路由，LLM 只兜模糊意图——路由漏判被工程手段封死 |
| 2 | **双层安全防线** | `orchestration/struct/safety.py` | 正则前置（快）+ LLM 结构化兜底（泛化），医疗安全不许单点 |
| 3 | **分层记忆（S1 摘要折叠 + S2 权益私有镜像）** | `orchestration/struct/memory.py` | 长会话不爆 token；跨轮预约权益零丢失、零重复查询 |
| 4 | **跨请求 7 阶段预约状态机** | `orchestration/sub_agent/rights_agent.py` | checkpointer 驱动，对话中断/重启后流程精确续走 |
| 5 | **全链路 8 个 Pydantic Schema 契约** | `orchestration/struct/schemas.py` | LLM 输出全部结构化，解析失败自动降级，接口永不裸奔 |
| 6 | **进程级 MCP 网关（订阅式发现+熔断+LB+工具收敛）** | `tools/mcp_gateway/`（`tools/mcp.py` 兼容门面） | 注册表差集判定、半开优先探测、异常分层降级、`stats()` 全链路观测 |
| 7 | **知识库权威源管道** | MCP Server `KbDocService`/`RagDocChangeConsumer` | 单一写入口 + 事件驱动 + 幂等/二次比对 + 定时兜底重建，索引终态收敛 |
| 8 | **混合检索（向量+BM25→RRF）与降级** | MCP Server `RagTool`；YiBot `data/vectorstore/core/hybird.py`（Chroma 0.6 + BM25 0.4 本地降级） | 双路互为备份，`hitFrom` 可解释，空结果不编造 |
| 9 | **双链路会话持久化** | `data/session_manager.py`（全异步）+ `AIOMySQLSaver` | 图状态与业务回放解耦，各自演进互不绑架 |
| 10 | **前端会话双轨 + 临时 ID 迁移** | Chatte `App.tsx` | 实时会话不查库、历史会话库回放；新会话 ID 平滑迁移无闪烁 |
| 11 | **前端 SSE 流式预留（含自动降级）** | Chatte `api/chat.ts` | 后端未流式也能跑，一旦升级零前端改动 |
| 12 | **管理面与对话面隔离** | Chatte Admin 页直连 MCP Server 8090 | 文档运维流量不打扰问诊链路 |
| 13 | **JWT 双令牌鉴权（前后端全链路）** | `core/security.py` + `api/deps/auth.py` + Chatte `src/api/{http,tokenStore,auth}.ts` | 双密钥分离 + 原子轮换 + 登出即吊销 + 401 单飞续期，query 冒充无效 |
| 14 | **APISIX 流量治理** | `deploy/` + `scripts/apisix_admin_setup.py` | 长耗时 LLM 链路的并发/速率/计数分层限流 + 熔断半开；演练 21 次 429 / 熔断 32ms 快败 / 半开恢复全过 |
| 15 | **LLM Token 配额** | `core/quota.py` + `model/callbacks/token_meter.py` | 一处回调全覆盖调用点、超限进图前拦截（编排零调用）、跨 loop 安全入账，成本可控 |
| 16 | **全链路可观测** | `core/logging.py` + `api/responses.py` | trace_id 贯穿 + 敏感脱敏 + 统一业务码，慢轮次从「看日志猜」到「按 trace 定位」 |
| 17 | **四层架构 + TDD 工程底座** | `scripts/check_layering.py` + `tests/`（106 项） | 依赖单向静态强制；TDD 红→绿可追溯；e2e 发现并修复 3 项真实缺陷（存量 RAG 崩溃/跨 loop 池污染等） |


---

## 7. 已知限制与风险

| # | 限制 | 影响 | 位置 |
|---|---|---|---|
| 1 | 权益/预约 MCP 工具为 mock：`appoint_service` 无落库、无机构确认回传通道，`release_right`（释放权益）不存在 | 预约只到"提交成功"，超时取消/权益回滚全链路缺失（见 §8.2） | MCP Server `RightTool.java` |
| 2 | 后端 `/chat/agent` 未流式（一次性 JSON） | 长回复等待感明显；前端与网关 SSE 参数均已就绪（`deploy/` 预置 300s/禁缓冲），后端补流式即点亮 | YiBot `api/chat.py` |
| 3 | 图内回复不自动落业务库，依赖前端逐条上报 `message/save` | 前端漏报/异常退出时历史回放缺消息（双链路不一致窗口） | YiBot `api/chat.py` + Chatte `App.tsx` |
| 4 | ~~接口无鉴权~~ **✅ 已解决**（JWT 双令牌 + APISIX；会话属主校验；query 过渡期兼容通道） | 遗留：兼容通道下线（告警归零一个发布周期后移除）；httpOnly Cookie 方案登记 issue | 三端 |
| 5 | MCP 路径依赖环境变量对齐：YiBot 默认拼 `/sse`，MCP Server 实际为 STREAMABLE `/mcp`（靠 SSE 失败→降级同 URL streamable 才通） | 配置错误时多一次失败重连；建议 `MCP_SSE_PATH=/mcp` 显式声明 | YiBot `tools/mcp.py`、MCP Server `application.yml` |
| 6 | ~~recursion_limit 缺失~~ **✅ 已解决**（`ORCH_RECURSION_LIMIT=25` 可配）；LLM 层超时/重试已可配（Settings）；MCP 网关超时统一 | 残余：网关 upstream 60s 默认超时需调 300s（etcd 模式经 Admin API） | YiBot `api/chat.py`、`model/provider.py` |
| 7 | 工具调用无重试（网络抖动直接失败给到 LLM 兜底话术） | 可用性依赖单次成功率 | YiBot `tools/mcp.py` |
| 8 | `chit_chat` / `search_agent`（联网 Tavily）已实现未挂载到路由表 | 闲聊与联网搜索场景实际不可达 | YiBot `orchestration/supervisor.py` |
| 9 | 密钥治理：YiBot 侧 **✅ 已出库**（`.env.dev` 含 5 密钥 + 高德 Key 移出 git 追踪，`.gitignore` 规范 + `.env.example` 模板）| 残余：git **历史**中的密钥仍需各平台轮换作废；MCP Server `application.yml` 明文 Key 待轮换 | MCP Server `application.yml` |
| 10 | 医疗合规审计缺失：无全链路操作留痕、无模型版本/prompt 版本快照 | 生产化前置项 | 三端 |


---

## 8. 未来探索方向

### 8.1 流式体验闭环（优先级：最高）

**现状**：前端 `streamChatReply` 已完整支持 SSE（增量渲染、[DONE]、AbortSignal、非流式自动降级）；后端 `/chat/agent` 仍是阻塞式一次性 JSON。

**改造**：FastAPI 侧新增（或改造为）`StreamingResponse(media_type="text/event-stream")`，LangGraph 侧以 `graph.astream_events(input, version="v2")` 逐 token 下发：

```
data: {"content": "您"}
data: {"content": "好"}
data: {"content": "，"}
...
data: {"content": "", "need_emergency": false, "active_agent": "symptom"}   # 尾帧带元信息
data: [DONE]
```

前端解析已兼容此格式，**零前端改动点亮**。配套收益：多轮预约的"正在查询门店…"等阶段事件也可作为 SSE 中间帧下发，体验从"等 10 秒出全文"变为"秒级首字+过程可见"。

### 8.2 预约全生命周期编排（Temporal，优先级：高）

**边界原则**：LangGraph 管**对话内**编排（秒级、轮内决策图）；Temporal 管**对话外**业务生命周期（下单成功后的长周期流程）。两者以旁路拆分集成，不把 Temporal 塞进图节点。

```
现状（断点）：appoint_service(mock) ──▶ "预约成功"（全链路终点）

目标（Temporal Workflow：AppointmentLifecycle）：
  下单成功 ──▶ Activity: 写 appointment 业务表(submitted/confirming)
           ├──▶ Timer(等机构确认, 如 2h)
           │      ├── Signal: 机构确认回调 → confirmed → 就诊前 24h Timer → 提醒 → 随访
           │      └── 超时 → 补偿: cancel + Activity: release_right 释放权益 → 通知用户
           └── Signal: 用户主动取消 → 同上补偿
```

**为什么是 Temporal 的标准场景**（四项全中）：长周期 Timer（小时/天级）、外部事件（Signal：机构回调/用户取消）、补偿事务（超时释放权益，失败自动重试至一致）、全程可观测（每个预约一条可追溯的执行历史）。

**落地前置条件**（均为业务决策，非技术问题）：
1. 机构确认结果回传方式：回调（MCP Server 暴露回调接口）还是轮询（补 `query_appoint_status` 工具）；
2. `release_right` 工具需在 MCP Server 实现（当前仅有 `valid_right` 校验）；
3. 提醒/随访触达通道：短信/推送，还是用户下次进入会话时由 Agent 主动发起（后者可复用 LangGraph `interrupt`）。

**触发时机**：预约日均千单以上 / 出现真实资损（超时未释放权益引发客诉）/ 出现第 2 条以上长周期流程时引入；此前可先用「MySQL 状态表 + APScheduler 扫描」过渡（schema 已规划：`status: submitted→confirming→confirmed/cancelled_timeout/cancelled_user→reminded→followed_up` + `confirm_deadline` + 幂等字段）。

### 8.3 记忆体系演进

- ~~**S3（同构私有记忆）**：symptom / education / triage 各自增加私有记忆槽（症状采集断点续问、科普不重复推、分诊结论沉淀），复用 S2 `rights_memory` 的成熟模式~~ **✅ 已落地**（`openspec/changes/s3-private-memory`：四件套单一来源 `struct/memory.py`、全量用户消息镜像（含 S3 对齐修正——原 rights 尾段语义漏分隔用户消息）、领域折叠摘要 ×3、10 出口双写、消费私有视图隔离他 Agent 回复；e2e 断点续问验证通过）；
- **S4（类型化记忆）**：`rights_memory` 等槽位从 dict 升级为 Pydantic 模型，schema 校验前置到记忆读写；
- **长期用户健康画像**：跨会话聚合（既往分诊史/过敏史/慢病标签），入库独立 `user_profile` 表，问诊时注入 Supervisor 与 symptom/triage 的上下文——从"记得这轮对话"进化到"记得这个用户"。


### 8.4 检索质量进阶

- **精排（Rerank）**：RRF 粗排 top10~20 后接交叉编码器精排（DashScope `gte-rerank` / 本地 bge-reranker），科普引用准确率有望显著提升；
- **查询改写**：多轮对话中用户问句常含指代（"那这个药呢"），education Agent 检索前用轻量 LLM 结合会话改写为独立查询（含 HyDE 方向探索）；
- **评测驱动**：建设检索评测集（query→应命中文档标注），召回率/MRR 纳入 CI，避免调参凭感觉；
- **索引侧**：BM25 中文分词优化（当前 Lucene Analyzer）、医学同义词表扩展（"心梗/心肌梗死/AMI"）。

### 8.5 安全与合规

- ~~**鉴权**：JWT（登录颁发，`/chat/*`、`/rag/admin/*` 统一校验），前端 fetch 封装注入 Authorization~~ **✅ 已落地**（双令牌 + 网关 + 属主校验，见 §2.6/§3.5）；
- **Agent 评测与红队**：分诊准确率评测集（P0~P3 标注语料）、越权/诱导/幻觉红队用例回归；
- **审计合规**：全链路操作留痕已有基础（trace_id + 结构化日志 + prompt 集中版本化），待补：模型版本快照、引用文档/工具调用留痕入库。

### 8.6 工程化与可观测

- ~~`graph.invoke` 补 `recursion_limit`（低垂果实）~~ **✅ 已落地**（`ORCH_RECURSION_LIMIT` 可配）；LLM 超时/重试/温度已走 Settings；
- ~~统一超时/重试~~ MCP 调用已具备失败换实例重试 + 熔断；工具级 `tenacity` 指数退避待引入；
- ~~CI/CD 与容器化~~ 已有：pytest 106 项 + `check_layering.py` 依赖检查 + `DRILL.md` 网关演练基线；待补：CI 流水线、三端镜像化（前端 Nginx / YiBot uv / MCP Server JRE）、docker-compose 一键起全套依赖；
- **全链路追踪**：trace_id 已贯穿三端（结构化日志）；LangSmith 或 OpenTelemetry 瀑布图为下一步。

### 8.7 能力扩展

- **挂载 chit_chat / search_agent**：路由表加两项即可激活闲聊与 Tavily 联网搜索（代码已就绪）；
- **多模态问诊**：报告单/患处照片上传（VLM 识别 → 注入 symptom 采集），老年人语音输入（ASR → 同链路）；
- **主动式健康管理**：结合 §8.2 的随访流程，Agent 在用户进入会话时主动发起随访追问、复诊提醒——平台从"被动应答"升级为"主动关怀"。

---

## 9. 部署与配置

### 9.1 端口与关键环境变量

| 服务 | 端口 | 关键配置 |
|---|---|---|
| Chatte 前端 | 5173（dev） | `VITE_API_BASE_URL`（**网关 :9080**）、`VITE_RAG_API_BASE_URL`（MCP Server） |
| **APISIX 网关** | **9080（入口）/ 9180（Admin API）** | `deploy/`（standalone：routes.yaml）；etcd 模式：`APISIX_ADMIN_KEY`/`APISIX_REDIS_PASSWORD` + `scripts/apisix_admin_setup.py` 注入 |
| YiBot 后端 | 8000（不外露） | `config/settings.py` 集中：`GLM_*`、`MYSQL_*`、`REDIS_*`、`NACOS_*`、`AMAP_KEY`、`JWT_SECRET`/`JWT_REFRESH_SECRET`、`JWT_*_TTL`、`LLM_DAILY_TOKEN_QUOTA`、`AUTH_ENABLED`、`QUOTA_ENFORCE` 等，模板见 `.env.example` |
| MCP Tool Server | 8090 | `spring.ai.mcp.server`（STREAMABLE `/mcp`）、`rocketmq.proxy-endpoint`、`qdrant.rest-url`、`dashscope.*`、`rag.recall.*`（**API Key 应改环境变量注入**） |

### 9.2 启动顺序建议

```
1. 基础设施：MySQL → Redis → Nacos → RocketMQ(proxy) → Qdrant
2. MCP Tool Server（等 Nacos 注册完成，含 BM25 首建）
3. YiBot 后端（uvicorn main:app --host 0.0.0.0 --port 8000）
4. APISIX 网关（deploy/ compose 或 apisix_admin_setup.py 注入；压测/熔断演练见 DRILL.md）
5. Chatte 前端（npm run dev，VITE_API_BASE_URL 切网关 9080）
6. 知识库预填充：Admin 页上传文档 → 观察 MQ 消费日志 → education Agent 验证召回
7. 验收冒烟：登录 → 带令牌问诊 → /user/quota 看 token 计量增长（README §6.3 一分钟链路）
```

### 9.3 相关文档

- 产品与接口说明：[`/README.md`](../README.md)
- 前端仓库：`FRONT/Chatte`（详见其 README）
- MCP 工具服务仓库：`JAVA/work/mcp-servers`

---

*本文档基于代码现状编写，所有亮点与限制均标注代码出处；基线 2026-11-02（生产化改造合入后）。§8 为规划项，落地前请以最新代码为准；生产化全过程与实施差异见 [`技改.md`](../技改.md) §9。*







