# 简历项目素材：YiBot 医疗多 Agent 智能问诊平台

> 用法：按目标岗位挑选一个版本贴入简历；`【】`内为需你补充的真实数据（时间、指标、链接），未证实前不要编造数字。
> 素材来源：`docs/ARCHITECTURE.md`（三端架构文档）与代码现状，每条 bullet 均有代码出处。

---

## 项目速览（简历项目名 + 一句话描述）

**YiBot —— 医疗多 Agent 智能问诊平台**（个人全栈项目）【起止时间：20XX.XX - 至今】

基于 LangGraph 的医疗多 Agent 分诊问诊平台：Supervisor 路由 + 4 个专科 Agent（症状采集 / 智能分诊 / 健康科普 / 权益预约），三端协同（React 前端 + FastAPI 后端 + Spring AI MCP 工具服务），打通「对话内编排 — 外部工具调用 — 知识库检索」全链路。

**技术栈**：LangGraph / LangChain / FastAPI / Pydantic / GLM-4（OpenAI 兼容）/ MySQL / Redis / Nacos / MCP / Spring AI / Qdrant / RocketMQ / React 19 / TypeScript / Vite

---

## 版本一：AI 应用开发方向（主推，6 条）

**YiBot 医疗多 Agent 智能问诊平台** —— 独立设计开发（前端 / Agent 后端 / 工具服务）

- **多 Agent 编排**：基于 LangGraph StateGraph 设计「Supervisor 路由 + 症状采集 / 分级分诊（P0~P3）/ 健康科普 / 权益预约」4 个子 Agent 架构；采用**关键词硬路由前置 + LLM 结构化路由兜底**双层决策，工程手段封堵纯模型路由的漏判风险；全链路 8 个 Pydantic Schema 约束 LLM 输出，解析失败自动降级，接口层零裸奔。

- **分层记忆与跨请求状态机**：设计两级会话记忆——全局 15 轮滑窗 + 超窗自动折叠摘要、权益 Agent 私有记忆镜像（权益列表/校验/锁定状态跨轮保持，零重复查询）；基于 MySQL Checkpointer 实现 **7 阶段预约状态机**，用户中断对话、服务重启后流程可精确续走，非法阶段跳转被拒。

- **医疗级双层安全防线**：正则急症关键词/黑名单**前置拦截**（快速确定）+ LLM 结构化安全判定**兜底**（泛化覆盖），`need_emergency` 紧急标志贯穿全图任意节点，命中即触发紧急话术与就医引导。

- **企业级 MCP 工具链**：Python 侧实现 **Nacos 服务发现（健康实例过滤+随机负载）+ SSE→Streamable HTTP 传输自动降级 + per-call 无状态会话**的 MCP 客户端，打通 Java Spring AI MCP Server 暴露的 6 个工具（权益查询/校验/预约、门店、天气、知识库检索），并做 Spring AI 兼容性适配。

- **RAG 混合检索管道**（Java 侧）：设计知识库「**权威源单一写入口**（先落库、服务端 md5 判变化、无变化不广播）→ RocketMQ 事件驱动 → **向量(Qdrant)+BM25 双索引** → **RRF 融合排序(k=60)**」全管道；消费端幂等（msg_id 去重 + 消息 md5 与权威源二次比对防乱序）+ 每日全量重建兜底收敛；检索双路互为降级备份，空结果不编造。

- **工程化与体验**：双链路会话持久化（LangGraph checkpoints 管图状态恢复 / Redis 15min 滑动缓存 + MySQL 异步落库管业务回放，两链路解耦）；前端已就绪 **SSE 流式消费**（兼容 OpenAI/自定义双格式、支持中断与非流式自动降级），为后端流式升级预留零成本接入点。


---

## 版本二：精简 3 条（简历空间紧张时）

**YiBot 医疗多 Agent 智能问诊平台**（独立开发）— LangGraph / FastAPI / MCP / Spring AI / Qdrant / React

- 基于 LangGraph 构建 Supervisor + 4 专科 Agent（症状采集/分诊/科普/权益预约）问诊系统：硬路由+LLM 双层决策、Pydantic 全链路结构化输出、正则+LLM 双层医疗安全防线。
- 设计分层记忆（15 轮滑窗折叠 + 权益私有镜像）与基于 Checkpointer 的 7 阶段跨请求预约状态机；MCP 客户端支持 Nacos 发现、SSE→Streamable 降级、per-call 无状态调用。
- 建设 RAG 知识库管道：权威源单一写入口 + RocketMQ 事件驱动 + 向量/BM25 双索引 RRF 融合（幂等消费 + 定时重建兜底），三端协同（React 19 前端已支持 SSE 流式）。

---

## 版本三：Java 后端方向（投 Java 岗时，突出 MCP Server 与管道）

**医疗知识库 MCP 工具服务**（Spring Boot / Spring AI / RocketMQ / Qdrant / Nacos）

- 基于 **Spring AI MCP**（STREAMABLE 协议）开发工具服务，暴露权益/门店/天气/知识库检索等 6 个 `@McpTool`，经 Nacos 注册供 LangGraph 后端消费；解决 Nacos Client 注册时序 BUG（ApplicationReady 后延迟手动注册 + 强制端口覆盖）。
- 设计知识库「**权威源驱动**」架构：MySQL kb_doc 单一写入口，服务端 md5/标题/分组比对判定变更（杜绝无效广播），变更经 RocketMQ 事件驱动同步至 Qdrant 向量（DashScope embedding 1024 维，批量 20 条/秒级刷盘）与本地 BM25 双索引。
- 消费端可靠性：msg_id 幂等去重 + 消息 md5 与权威源二次比对（防乱序/过期消息）+ 失败重试 3 次死信告警 + 每日 BM25 全量重建/每周 Qdrant 重灌兜底；写路径分级容错（新增 MQ 失败回滚落库，更新走最终一致）。
- 提供文档管理后台 REST（上传/网页抓取/粘贴/编辑/软删恢复/手动重建），前端管理页直连，管理流量与对话流量天然隔离。

---

## 可量化数据点（优先填真实测量值）

| 数据 | 简历可用表述 | 来源 |
|---|---|---|
| Agent / Schema / 工具规模 | 4 个子 Agent + Supervisor、8 个 Pydantic Schema、6 个 MCP 工具 | 代码事实 |
| 预约状态机 | 7 阶段跨请求流转 | `rights_agent.py` |
| 记忆窗口 | 全局 15 轮滑窗 + 超窗折叠 | `memory.py` |
| 检索配置 | 向量 top10 + BM25 top10 → RRF(k=60)，topK≤5，六大健康分组 | `RagTool.java` |
| 知识管道 | 分块 500/重叠 100；批量刷盘 20 条/1s；每日 03:00 重建 | `application.yml` |
| 前端规模 | React 19 零重型依赖，约 1500 行核心代码 | Chatte `src/` |
| 【需补测】 | 首轮响应 P50/P95、单轮 LangGraph 节点跳转次数、检索召回率/MRR、分诊准确率（建议建评测集后填） | 自测 |

---

## 面试深挖预案（每条亮点背后的"为什么"）

1. **为什么路由要硬规则前置？** 纯 LLM 路由存在漏判且不可解释；急症/预约等高危意图必须确定性命中，LLM 只兜模糊地带。
2. **为什么 MCP 用 per-call 会话而非长连接复用？** 无长连接状态即无 keep-alive 断连/并发复用问题，代价是握手开销，工具调用频度下可接受；且天然适配多实例负载。
3. **为什么新增失败回滚、更新失败不回滚？** 新增回滚保证调用方可安全重传（强一致）；更新时权威源已是最新，索引差异由每日重建收敛（最终一致）——按资损风险分级选择一致性强度。
4. **RRF 为什么 k=60？** 业界标准平滑常数，抑制单路排名抖动；两路 top10 融合后截断 topK≤5 控制上下文长度。
5. **预约状态机为什么放 Checkpointer 而非业务表？** 对话内流程状态与图状态同生命周期，随图持久化免费获得跨请求恢复；业务表留给未来的机构确认异步链路（Temporal 场景）。
6. **15 轮滑窗+折叠怎么实现？** 超窗旧消息 LLM 摘要压缩为一段历史概要注入，保留近 15 轮原文，token 有界。
7. **如果预约要等机构数小时后确认怎么办？** 对话内 LangGraph / 对话外 Temporal（或先 MySQL 状态表+定时扫描），旁路拆分而非把 Temporal 塞进图节点——能讲清边界原则是加分项。

---

## ATS 技术关键词

`LangGraph` `LangChain` `Multi-Agent` `MCP (Model Context Protocol)` `Spring AI` `RAG` `Hybrid Retrieval` `RRF` `Qdrant` `BM25` `Embedding` `FastAPI` `Pydantic` `结构化输出` `Checkpointer` `Nacos` `RocketMQ` `Redis` `MySQL` `React 19` `TypeScript` `Vite` `SSE` `GLM` `医疗AI` `分诊`

---

*建议投递组合：AI 应用开发岗用版本一（全 6 条）；通用后端岗用版本二；Java 岗用版本三 + 版本二第 2 条。项目链接填 YiBot 仓库地址【待补】。*

