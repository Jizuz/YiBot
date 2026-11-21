# YiBot — LangGraph 多 Agent 医疗问诊平台（DubheHub 统一网关协同）

> **编排智能 × 生产级底座 × 统一网关协同**的完整参考实现：
> 分层编排 · 硬路由保证 · 双层安全 · 分层记忆 · 跨请求预约状态机 · MCP 工具经统一网关行级权限收口 · OpenAI 兼容流式对话 · 双源身份复核 · LLM Token 配额 · 全链路可观测 · **TDD 263 测试**

## 1. 整体架构（统一网关终态）

```
Chatte 前端 :5173（React 19 · authFetch 单飞续期）
 │ Bearer {access(HS256·K, sub+scopes, YiBot 签发)}
 ▼
┌────────────── DubheHub 统一网关 :19080（唯一入口，本仓库自带 APISIX 已删除）──────────────┐
│ /agent/v1/chat/completions(sse: 心跳/双通道取消/零改写透传)  /user/* /chat/* /rag/*      │
│ (auth: 验签→Redis限流→剥离伪造X-User-Id→注入身份头)  /user/login(直通限流)                │
│ /agent/v1/mcp/yibot-tools(mcp: Scope L1/L2行级权限→凭证即焚→Nacos discovery→mcp-servers)│
└──────┬──────────────────────────────────────────────────────────────────────┬───────────┘
       │ Authorization 原样透传                                                │ agent-token
       ▼                                                                        │ + OBO 用户令牌
┌─ YiBot :8000 ─────────────────────────────────────────────────────────────┐  │
│ api/  openai_compat(OpenAI兼容SSE+cancel幂等) · deps/auth(双源身份)       │  │
│       middleware_gateway_context(OBO委托contextvar) · routes×4            │  │
│ core/ security(双令牌+网关格式sub/scopes) · request_context · quota       │  │
│       metering_report(计量上报控制面) · logging/biz_codes                 │  │
│ orchestration/  supervisor(状态标记硬路由) · sub_agent×4 · struct(记忆)   │  │
│ model/  provider(LLM容灾) · callbacks/token_meter(全局计量)              │  │
│ tools/  mcp_gateway(gateway_channel: 网关通道/能力集市/OBO) ◄────────────┼──┘
│ data/  mysql(Checkpointer) · redis · vectorstore(Chroma+BM25混合)         │
└────────────────────────────────────────────────────────────────────────────┘

控制面(DubheHub) ←计量上报/agent-token签发/能力集市    mcp-servers :8090(6工具)
```

**YiBot 在网关架构中的双重角色**：
- **业务 Agent**：MCP 工具调用全部经网关（鉴权/行级权限/熔断限流由网关承担，自建 Nacos 订阅/LB/熔断已删除）；
- **会话管理面（session-service）**：`/user/login` 签发**网关可验签格式**的 access（`sub`+`scopes`，密钥=网关根密钥 K）——登录/续期/吊销/封号语义归属 YiBot，网关只验签。

## 2. 四类核心问诊能力

| 能力 | Agent | 特性 |
|---|---|---|
| 症状采集 | `symptom_agent` | 5 维结构化追问（部位/性质/时长/频率/诱因），独立进度判断器 + 3 轮硬上限 |
| 智能分诊 | `triage_agent` | P0~P3 紧急度 + 科室推荐；红旗症状正则前置与 LLM 分级**取更紧急者**；P0 直达急救通道 |
| 健康科普 | `education_agent` | 网关 MCP `search_knowledge_base`（向量+BM25 双路）+ 本地 RAG 降级；越界硬路由转「采集→分诊」 |
| 权益服务 | `rights_agent` | 网关 MCP 查权益/门店 + **跨请求 7 阶段预约状态机**（槽位抽取→核验→选店→下单，Checkpointer 持久化） |

## 3. 编排智能（关键链路系统保证）

- **状态标记硬路由**：`SupervisorDecision` 结构化路由 + 状态标记兜底——`pending_symptom_collect`（科普越界强制转采集）/ `pending_triage`（采集完成强制分诊）/ `appointing`（预约中无条件回权益 Agent 防漂移）；死循环守卫 + `recursion_limit` 硬上限；
- **双层安全**：规则层（红旗正则前置）+ LLM 层取更紧急者；科普越界正则拦截 + `out_of_scope` 结构化二次兜底；**检索为空不编造**如实转介；
- **分层记忆**：全局 15 轮滚动窗口 + LLM 折叠摘要（`RemoveMessage` 物理删旧控 token）；四子 Agent 同构私有记忆（领域摘要 + 全量用户消息镜像 + 10 出口双写）；折叠失败全程降级不阻塞；
- **跨请求状态机**：`AppointingTurn` 结构化抽槽（脏值防御/序号消解/两次失败委婉终止），跨请求经 Checkpointer 存活；
- 全链路结构化输出：8 个 Pydantic Schema 覆盖全部决策点。

## 4. 生产级底座 + 统一网关协同（unify-gateway 交付）

| 特性 | 实现 |
|---|---|
| **网关格式令牌签发** | access 新增 `sub`/`scopes`（`build_user_scopes` 按用户生成 `rights:{uid}:read/write` 等），密钥=根密钥 K；**登录响应结构不变（前端无感）**；refresh 独立密钥不经网关 |
| **双源身份复核** | 网关来源（`X-User-Id` + 信任开关）→ 采纳 + **复核仍执行**（透传令牌本地验签 + jti 黑名单 + DB 禁用——登出/封号即时性由本层守住）；头/令牌 uid 不一致拒绝；开关关=全量回退本地验签（紧急回退） |
| **OBO 行级数据权限** | 中间件捕获透传 Authorization 至 contextvar → MCP 调用自动携带 `X-On-Behalf-Of` → 网关按用户 scopes 判定（用户只能查自己权益） |
| **MCP 网关通道** | `gateway_channel.py`：method=工具名 JSON-RPC + 全错误码映射（403 scope→「当前用户无权」话术）；能力集市 `capability/list` TTL 缓存发现；本地参数校验 fail-fast 前置 |
| **OpenAI 兼容 SSE** | `POST /v1/chat/completions`（chunk 帧序列+[DONE]，X-Request-Id 贯穿，`stream=false` JSON 兼容）+ `POST /v1/chat/cancel`（幂等取消 asyncio 任务） |
| **配额前置拦截** | 进图之前 `quota.check`——超限 429 **零 LLM 成本**；80% 预警话术；`/user/quota` 查询 |
| **全局 Token 计量** | 单一 `CallbackHandler` 覆盖 supervisor/子 Agent/记忆折叠/路由全部调用点（含网关不可见的进程内调用）；跨 loop 安全（队列+常驻 worker）；**可选上报控制面**（同批合并、失败不阻断） |
| **JWT 双令牌** | 双密钥分离 + Redis 原子轮换（GETDEL 单次有效）+ 登出吊销 + DB 禁用复核（30min 窗口） |
| **LLM 容灾** | 候选链故障切换（准入探活 + 半开探测），出站调用网关不可见、永不收敛 |
| **被网关替代代码已全删** | 自有 APISIX（deploy/ 三件套+注入脚本+CORS）、Nacos 订阅、实例 LB/熔断/换实例重试——`grep` 归零验证，不留双轨 |

## 5. 接口一览

| 分组 | 路径 | 说明 |
|---|---|---|
| 鉴权（网关直通/透传） | `POST /user/login` `/user/token/refresh` `/user/logout` `GET /user/quota` | 登录即注册/原子轮换/吊销/用量 |
| **OpenAI 兼容（网关 sse）** | `POST /v1/chat/completions` `/v1/chat/cancel` | 流式 chunk+[DONE] / 幂等取消 |
| 问诊（网关 auth） | `GET /chat/agent` `/chat/llm` `/chat/message/save` `/chat/session/*` | 多 Agent 问诊/消息/会话（属主校验） |
| 知识库（网关 auth） | `/rag/save/file` `/rag/save/web` `/rag/delete` `/rag/search` | 本地 RAG 降级库管理 |
| MCP 工具 | 经 DubheHub 网关 `/agent/v1/mcp/yibot-tools` | 6 工具（天气/权益/核验/预约/门店/知识库） |

统一响应 `{code, msg, data, trace_id}`；业务码 0/40101-40105/42901/50000。

## 6. 快速开始

```bash
# Python 3.13；依赖 FastAPI + LangGraph/LangChain + pyjwt + fakeredis + alembic
cp .env.example .env   # GLM/MySQL/Redis/AMAP/JWT_SECRET(=根密钥K)/DUBHEHUB_* 等

# 1) 统一网关（DubheHub 仓库：控制面+APISIX+一次性注册，见其 README §7）
# 2) 后端
uvicorn main:app --host 0.0.0.0 --port 8000
# 3) 前端
cd FRONT/Chatte && npm run dev    # VITE_API_BASE_URL 指向网关 :19080
```

## 7. 测试与质量

```bash
.venv/bin/python -m pytest tests/ -q        # 263 项全绿（TDD 红→绿可追溯）
.venv/bin/python scripts/check_layering.py # 依赖方向静态检查（api→orchestration→model/tools→data）
.venv/bin/python scripts/test_mcp_gateway_offline.py  # 网关通道离线自测
```

覆盖矩阵：JWT 全场景（篡改/过期/轮换/吊销/禁用/网关格式）、双源身份（采纳/复核/一致性/回退开关）、
网关通道（组包/解析/全错误码/OBO）、SSE 端点（chunk/取消/配额不进图）、OBO 行级权限、
配额超限零调用断言、编排私有记忆断点续问、依赖方向零违规。

## 8. 演进路线

| 阶段 | 内容 | 状态 |
|---|---|---|
| S1-S3 | Supervisor 全局记忆 / rights 私有记忆+状态机 / 四子 Agent 同构私有记忆 | ✅ e2e 验证 |
| 生产化 | JWT 双令牌 / 配额 / 四层归位 / TDD | ✅（prod-arch-refactor） |
| **统一网关** | **网关格式签发 / 双源身份 / OBO 行级权限 / MCP 通道 / OpenAI SSE / 计量上报 / 网关替代代码全删** | **✅ 交付（unify-gateway，263 全绿）** |
| W8 联调 | e2e 21 场景 + Chatte 切网关发布 | ⏳ 待执行 |
| 后续 | 类型化记忆 / Temporal 预约全生命周期 / 检索 Rerank / 健康画像 | 规划（`docs/ARCHITECTURE.md` §8） |

## 相关文档

- 统一网关对接方案全文：[`网关对接改造.md`](./网关对接改造.md)（V2.0 终态 + 代码级事实索引）
- 架构细节：[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) · 变更管理：[`openspec/changes/`](./openspec/changes/)

## 免责声明

本项目用于多 Agent 编排技术与医疗信息分诊场景的**学习与研究演示**。分诊建议与科普内容不能替代执业医师诊断，紧急情况请立即拨打 120 或前往最近医院急诊科。
