# 技术方案：LLM 故障切换与降级（llm-failover）

## 上下文

**关联产物**：`llm-failover/proposal.md`（#1 智谱 GLM 备选已确认；#2/#3 默认口径）+ `specs/llm-failover/spec.md`（已评审）；方案蓝本 [`docs/模型降级容灾技改.md`](../../../docs/模型降级容灾技改.md) L1+L2。

**代码基线关键事实**（设计依据，2026-11-03）：
- **懒代理（异常拦截挂载点）**：`orchestration/model_provider.py` 的 `_LazyModelProxy.__getattr__` 当前**直接转发**属性（`getattr(get_model(name), attr)`）——callable 属性调用异常发生在代理之外；要拦截须在 `__getattr__` 内对 callable 返回**包装函数**（同步/异步分别包装）。各 Agent 持模块级 `model = get_orch_model()`，node 闭包经代理解析——**代理层增强 = 全部 Agent 零改动**。
- **模型工厂**：`model/provider.py::chat_model()` 单候选直读 `GLM_*`；`_TOKEN_METER` 进程级单例挂 callbacks——多候选构造时各实例分别挂载，计量自动跟随。
- **熔断参照**：`tools/mcp_gateway/instance_registry.py` 的 `InstanceState`（`breaker_state(now, cooldown)` 时间推导三态 + `probing` 在途锁 + `available()` 选择语义）——进程内、无外部状态，语义与数据结构可直接移植为 `ProviderState`。
- **异常类型面**：openai 客户端异常类齐全（`NotFoundError/APIStatusError/AuthenticationError/RateLimitError/APITimeoutError/...`，均携带 `status_code`）；langchain_openai 会再包一层（e2e 实证 `OpenAIModelNotFoundError`）——分类器须**双层映射**（langchain 包装异常 → openai 原生 → status_code 兜底）。
- **结构化调用面**：全项目 8+ 处 `model.with_structured_output(Schema).ainvoke(...)`；LangChain `with_fallbacks` 包装后无 `with_structured_output` 方法——代理的 `with_structured_output` 必须返回**自定义降级 Runnable**。
- **既有基建**：`config/settings.py`（pydantic-settings）、结构化日志（trace_id 贯穿）、lifespan 启停模式（meter worker / mcp_gateway 先例）、管理端点先例（`GET /user/quota`）。

## 目标 & 非目标

✅ 技术目标
- 故障三分类封闭判定（core 横切件）；三态熔断 + 当前主切换 + 请求级降级全部收敛在代理层与模型层，**Agent/编排层零改动**；
- 结构化调用降级全覆盖（自定义 Runnable）；探活准入 + 后台半开探测；观察模式逐字节现状兼容；failover 事件全量可观测 + 管理端点。

❌ 本次不做的技术改造
- L3（小模型分工/规则兜底话术）、tenacity、按厂商配额统计、多实例共享熔断状态（均登记 issue / 另立变更）；网关与前端零变更。

## 方案选型与对比

| # | 决策点 | 候选与对比 | 选型（结论） |
| - | ------ | ---------- | ------------ |
| 1 | **异常拦截层** | A. 代理 `__getattr__` 对 callable 返回包装函数（try/except→分类→处置→必要时换候选重试）：Agent 零改动红线达成；B. 自定义 BaseChatModel 子类聚合候选：需重实现 invoke/agenerate/stream 全家桶，且与 ChatOpenAI 版本耦合深；C. 改 8+ 调用点各自 try：违反零改动红线 | **A**（`inspect.iscoroutinefunction` 区分同步/异步包装；`with_structured_output` 特判走 #3） |
| 2 | **熔断状态载体** | A. Redis 共享状态（跨实例一致熔断/切换，多实例部署原生支持；复用既有 `data/redis_client.py`）；B. 进程内注册表（零网络依赖，但多实例各熔断各的——实例间状态分裂，A 实例已切备、B 实例仍打故障主 | **A：Redis 共享**（2026-11-03 评审确认；含降级兜底：Redis 不可达→各实例进程内独立状态保底，可用性优先） |
| 3 | **结构化降级兼容** | A. 自定义 `StructuredFallbackRunnable`：`ainvoke` 时对健康候选链逐个 `candidate.with_structured_output(schema)` 惰性包装逐个 try（结构化失败→同候选纯文本一次→下一候选）；B. 预包装缓存全部 schema 组合（schema 运行时传入，无法预知） | **A：惰性包装**（schema 仅在调用时可见） |
| 4 | **候选配置建模** | A. `LLM_PROVIDERS` JSON 数组环境变量 → pydantic 嵌套 `ProviderConfig` 列表；B. 扁平前缀变量解析（`LLM_PROVIDER_X_*`，pydantic-settings 不原生支持动态前缀） | **A**；**兼容回退**：未配置/解析失败 → 从现有 `GLM_*` 构造单候选（现状行为逐字节一致） |
| 5 | **半开探测触发** | A. 后台定时协程（lifespan 启停，复用 meter worker 先例：每 30s 扫 open 候选冷却期满→单次探测）；B. 惰性（下一请求先探测）：探测耗时拖慢首个用户请求 | **A：后台协程**（探测请求与用户请求解耦） |
| 6 | **请求级降级实现** | 代理包装内：SWITCHABLE 异常 → `registry.report_failure` → **当次调用立即取下一健康候选重试一次**（不等熔断窗口）；链尽上抛末级异常 | 代理内联（与 #1 同点收口） |
| 7 | **分类器位置** | `core/llm_errors.py`（横切：无业务依赖，可被 model 与未来调用方复用）；熔断注册表/候选构造落 `model/` | 依赖方向合法（model→core），check_layering 不变 |

## 架构设计

**故障处置数据流**：

```mermaid
flowchart LR
    AG[Agent 模块级 model=get_orch_model] -->|属性访问| PX[_LazyModelProxy 增强]
    PX -->|callable?| WR[包装函数 try/except]
    WR -->|with_structured_output| SF[StructuredFallbackRunnable]
    WR & SF -->|调用| RG[ProviderRegistry<br/>Redis共享态+进程内兜底<br/>健康者按配置序推导]
    RG -->|closed| C1[候选1 DashScope<br/>meter 已挂]
    RG -->|切换/降级| C2[候选2 智谱GLM<br/>meter 已挂]
    WR -->|异常| CL[core/llm_errors 分类器]
    CL -->|RETRYABLE| NT[已被原生重试消化<br/>不计数]
    CL -->|SWITCHABLE| RF[report_failure 计数<br/>达阈值→open+切主]
    CL -->|FATAL_BIZ| RA[原样穿透上抛]
    RF -.观察模式.-> WL[仅记 would_failover]
    PR[后台探测协程<br/>lifespan 启停] -->|冷却期满| RG
    ST[GET /user/llm-status] --> RG
```

**模块改动清单**：

```
core/llm_errors.py            # 【新增】故障分类器：classify(exc) -> RETRYABLE/SWITCHABLE/FATAL_BIZ
                              #   双层映射：langchain 包装异常 → openai 原生类型 → status_code 兜底
                              #   封闭分类表：404/401/403→SWITCHABLE；429/5xx/超时/连接→RETRYABLE；
                              #   上下文超限/内容安全→FATAL_BIZ；未知→RETRYABLE(保守不切换)
model/failover.py             # 【新增】ProviderConfig(pydantic) + ProviderRegistry（Redis 共享态）：
                              #   状态键 llm:fo:state:{name}（hash: state/opened_at，TTL 自愈）
                              #   计数键 llm:fo:fail:{name}（INCR 原子累计，成功 DEL 重置，TTL 防孤儿）
                              #   探测锁 llm:fo:probe:{name}（SET NX EX 跨实例单飞）
                              #   current()/healthy_chain()：读共享态推导（健康者按配置序），无集中主指针
                              #   report_failure/report_success：跨实例原子计数
                              #   snapshot()：管理端点数据（读共享态，无密钥）
                              #   Redis 不可达降级：进程内镜像状态兜底（事件日志提示降级）
model/probe.py                # 【新增】probe(candidate) 轻量 ainvoke + structured 冒烟；
                              #   start_probe_worker/stop_probe_worker（后台协程：open 候选冷却期满
                              #   → 抢 Redis 探测锁（NX）成功者单次探测 → 结果回写共享态（多实例其余实例读结果）；
                              #   复用 meter worker 启停先例）
model/fallback_wrapper.py     # 【新增】StructuredFallbackRunnable(schema, registry)：
                              #   ainvoke 对 healthy_chain 逐候选 with_structured_output(schema) try；
                              #   结构化失败→同候选纯文本一次→下一候选；链尽上抛末级
model/provider.py             # 【改】build_candidate_model(cfg) 多候选构造(各挂 _TOKEN_METER)；
                              #   chat_model() 保留=兼容回退(未配置候选链时从 GLM_* 构造单候选)
orchestration/model_provider.py #【改】_LazyModelProxy.__getattr__ callable 包装：
                              #   同步/异步分别包装；异常→classify→处置(计数/当次换候选重试一次/穿透)；
                              #   with_structured_output 特判→StructuredFallbackRunnable；
                              #   set_model 注入的 mock 直通(测试语义不变)
api/routes/llm_status.py      # 【新增】GET /user/llm-status（挂 get_current_user，统一响应）
config/settings.py            # 【改】LLM_PROVIDERS(JSON) + LLM_FAILOVER_ENABLED
                              #   + LLM_CIRCUIT_FAIL_THRESHOLD(3) + LLM_CIRCUIT_COOLDOWN(300)
main.py                       # 【改】lifespan：probe_all 启动探活 + start_probe_worker / stop
.env.example                  # 【改】候选链示例（含智谱 GLM 备选）
```

**关键交互时序（一次 SWITCHABLE 故障的请求级降级）**：

```
Agent: model.ainvoke(msgs)
 → 代理包装: cand = registry.current()  # 候选1
 → cand.ainvoke 抛 NotFoundError(404)
 → classify → SWITCHABLE
 → registry.report_failure("dashscope")  # 连续计数 1~N
 → 链未穷: cand2 = registry.healthy_chain()[1]  # 候选2
 → cand2.ainvoke(msgs) 成功 → registry.report_success("glm")
 → 返回结果（用户无感）；若计数达阈值 → dashscope 置 open + current 切 glm
```

**结构化调用同链路**：`model.with_structured_output(X)` → 代理特判 → `StructuredFallbackRunnable(X, registry)` → `ainvoke` 内对 healthy_chain 逐候选 `cand.with_structured_output(X).ainvoke(...)` try（某候选结构化抛错 → 同候选 `cand.ainvoke` 纯文本重试一次 → 仍败/异常分类 SWITCHABLE → 计数 + 下一候选）。

## 存储设计

### MySQL表变更
- **无**（熔断状态纯进程内运行态；spec 数据约束已定，多实例共享登记 issue）。

### Redis缓存设计
- **新增键（全部带 TTL，CR 红线）**：
  - `llm:fo:state:{name}` → hash `{state: closed|open, opened_at}`，TTL = 冷却×2（状态自愈，防孤儿键永久熔断）；
  - `llm:fo:fail:{name}` → int 连续失败计数（`INCR` 原子递增，`report_success` 时 `DEL` 重置；TTL = 冷却×2）；
  - `llm:fo:probe:{name}` → 探测单飞锁（`SET NX EX 探测超时+缓冲`）；
- 客户端复用 `data/redis_client.py`（redis.asyncio 单例，全实例同库即同视图）；
- **降级语义**：Redis 命令异常 → 读写降级进程内镜像状态（每实例独立，实例间短暂不一致可接受；`llm_fo_redis_degraded` 事件日志）；
- 探活/降级候选调用计量入既有 `quota:llm:*`（无新计量键）。

### ES/其他存储（按需）
- 不涉及。

## 接口契约

**内部（新增公开函数）**：
```python
# core/llm_errors.py
RETRYABLE / SWITCHABLE / FATAL_BIZ = "retryable" / "switchable" / "fatal_biz"
classify(exc: Exception) -> str          # 封闭分类表，未知归 RETRYABLE（保守不切换）
# model/failover.py
class ProviderConfig(BaseModel):         # name/base_url/api_key/model/timeout
class ProviderRegistry:
    current() -> tuple[str, ChatModel]   # 当前主(名, 实例)：健康者按配置序首个；全 open 取首位(open)
    healthy_chain() -> list[tuple[str, ChatModel]]
    report_failure(name, kind) -> None   # SWITCHABLE 计数；RETRYABLE/FATAL 不计
    report_success(name) -> None         # 连续计数重置
    snapshot() -> dict                   # [{name, state, consecutive_failures, model}]（无密钥）
get_registry() -> ProviderRegistry      # 进程单例（测试可 reset）
# model/probe.py
async probe_all(registry) -> None        # 启动探活：文本 ainvoke + structured 冒烟，失败剔除
start_probe_worker(registry) / stop_probe_worker()
```

**HTTP（新增）**：`GET /user/llm-status` → `ok({enabled, current, providers: snapshot()})`（挂既有鉴权，未登录 401）。

**兼容契约（不变量）**：
- `chat_model()` 签名与行为保留（单测/既有引用零破坏）；
- `set_model(mock)` 注入的实例**绕过 failover 直通**（测试语义与现状一致——特征测试锁定）；
- 未配置 `LLM_PROVIDERS` → registry 退化为单候选（GLM_* 直读），代理包装层观察模式语义=现状。

## 异步流程设计（无 MQ，进程内）

| 流程 | 触发 | 实现 | 失败策略 |
| ---- | ---- | ---- | -------- |
| 请求级降级 | 代理包装内 SWITCHABLE | 当次换下一健康候选重试一次（逐级，不循环） | 链尽上抛末级异常 |
| 熔断计数 | 同上 | report_failure（连续语义，成功重置） | 观察模式仅记 would_failover |
| 后台半开探测 | lifespan 协程每 30s 扫描 | open 候选冷却期满 → probing 锁内单次探测 | 探测失败维持 open（下轮再试）；异常只记日志 |
| 启动探活 | lifespan 启动 | probe_all：逐候选文本+结构化冒烟 | 失败候选不进链 + `llm_provider_unhealthy` |
| 探测/降级计量 | 各 LLM 调用 | 候选实例构造时挂 `_TOKEN_METER` | 既有配额口径（超限整轮 429 先行拦截） |

## 分布式事务 & 一致性策略

- **Redis 共享态为唯一事实源**（多实例一致视图）：状态读、健康链推导、快照端点全部读 Redis；写入仅计数 INCR / 状态迁移 / 探测结果回写，均为单键原子操作——无跨键事务需求；
- **无集中"当前主"指针**（去中心化推导）：各实例独立执行"健康候选按配置序取首"，同读一份共享态 → 天然收敛一致，无选主/脑裂面；
- 计数竞态：`INCR` 原子，跨实例阈值判定允许 ±1 近似（spec 并发规则已定）；达到阈值的实例执行状态写入（幂等：SET open 覆盖同值无害）；
- 半开探测跨实例单飞：Redis `SET NX EX` 锁，抢到者探测并回写结果，其余实例下轮读取（无重复探测、无探测风暴）；
- **Redis 不可达降级**：各实例进程内镜像状态独立兜底（可用性优先于一致性；恢复后以 Redis 为准，进程内镜像丢弃）；事件 `llm_fo_redis_degraded` 可观测。

## 限流、熔断、降级（APISIX）
- 网关零变更（LLM 为出站调用）；本能力的"熔断"即 ProviderRegistry 三态，属后端内部治理；
- 上游配额拦截先行：`/chat/agent` 配额 429 在进图前拦截，failover 不发生（既有口径不变）。

## 数据迁移 & 灰度策略
- **无迁移**：候选链为纯新增配置；未配置=现状（兼容回退）；
- **灰度路径**：①合入后默认 `LLM_FAILOVER_ENABLED=false`（观察模式）上线 → ②核对 `would_failover` 事件量与误判率（观察期 ≥3 天）→ ③开启切换（配置变更即生效，无发布）；
- **回滚**：开关置 false 即回现状（配置级，秒级）；极端情况 revert 代码（兼容回退保证未配置时行为一致）。

## 风险点、降级、回滚方案

> 重点：必须明确回滚路径，上线前确认可回滚

| 风险 | 影响等级 | 降级方案 | 回滚方式 |
| ---- | -------- | -------- | -------- |
| 备选模型结构化输出不兼容 | 高 | 启动探活结构化冒烟前置把关（不进链）；运行期结构化失败→同候选文本重试一次→下一候选 | 摘除候选配置 |
| 代理包装破坏既有调用语义（stream/批量等未覆盖方法） | 高 | 包装层对**全部 callable** 通用包裹（非白名单），异常分类表外一律穿透；特征测试锁定 set_model 直通与 chat_model 契约 | 开关 false（包装层走观察语义=现状）→ revert |
| 熔断误切（429 误判） | 中 | 分类表封闭：429 恒 RETRYABLE 不计数；未知异常恒 RETRYABLE（保守不切换） | 同上 |
| 后台探测协程泄漏/异常循环 | 中 | lifespan 对称启停（meter worker 同款）；探测异常仅记日志不抛 | stop_probe_worker |
| 切换后备选延迟/成本口径变化 | 低 | 候选独立 timeout；`llm_failover` 事件附成本提示；管理端点可见当前主 | 摘除候选 |
| 观察模式与切换行为不一致引入回归 | 中 | 关闭态特征测试：同一 mock 序列下开关前后行为逐项对照 | 开关 false |

## 监控、日志、告警
- 事件（结构化、含 trace_id）：`llm_failover` / `llm_circuit_open` / `llm_circuit_close` / `llm_probe_result` / `llm_provider_unhealthy` / `would_failover`；
- `GET /user/llm-status`：enabled / current / 各候选 state+consecutive_failures+model（无密钥）；
- 告警：本期日志关键字订阅（failover / provider_unhealthy / circuit_open 三关键字）；告警系统接入登记 issue。

## 测试方案
- **单元（TDD 红→绿）**：
  - `test_llm_errors.py`：分类矩阵（openai 各异常类 × status_code × langchain 包装层 × 上下文超限 × 未知异常→RETRYABLE）；
  - `test_failover_registry.py`（fakeredis）：三态迁移（连续计数/成功重置/阈值开/冷却满半开/探测成败回迁）、healthy_chain 序、snapshot 无密钥、跨实例计数近似（±1 容忍）、探测锁单飞（两个 registry 实例同库仅一方探测）、Redis 不可达降级进程内兜底、键 TTL 断言；
  - `test_proxy_failover.py`：代理包装——SWITCHABLE 当次换候选重试成功（用户无感）/链尽上抛末级/RETRYABLE 与 FATAL 穿透/`set_model` mock 直通不变/`chat_model()` 契约不变（现状特征测试）；
  - `test_fallback_wrapper.py`：结构化逐候选降级/同候选文本重试一次/全链失败上抛；
- **集成**：单实例链（双 FakeModel 主恒 404、备正常 → 3 请求熔断 → 后续走备 → 冷却期满 → 探测成功回切）；**多实例链**（两个 registry 共享同一 fakeredis → 实例 A 熔断主后实例 B 立即读到相同状态不再打主）；
- **e2e 门禁（真实环境）**：主模型名改错（模拟下线）→ 三链路 200 正常回复；恢复名 → 探测回切；`LLM_FAILOVER_ENABLED=false` 全程行为与现状对照一致；
- 既有 147 项不回退；`check_layering.py` 通过。

## CR评审检查清单（blocker / 建议项，直接用于PR评审）

🔴 阻断项（不满足不能合并）
- **零改动红线**：`orchestration/sub_agent/*` 与 `supervisor.py` 零 diff（failover 全部收敛在代理/模型层）；grep 核对 8+ 结构化调用点调用方式不变；
- **分类表封闭**：`core/llm_errors.py` 分类表外无散落判断；**429 恒 RETRYABLE、未知恒 RETRYABLE**（保守不切换）不得放宽；
- **计量跟随**：每个候选实例构造时必须挂 TokenMeter（grep build_candidate_model 断言 callbacks）；
- **密钥红线**：日志/异常消息/管理端点/snapshot 任何位置不得出现 api_key（脱敏中间件外再加显式断言）；
- **熔断语义**：RETRYABLE/FATAL 不计数；成功重置连续计数；open 期间不接流量（探测除外且跨实例单飞锁）；**新增 Redis 键全部带 TTL（项目既有红线），状态键 TTL=冷却x2 防孤儿永久熔断**；
- **兼容不变量**：`chat_model()` 与 `set_model` 直通契约由特征测试锁定；未配置候选链=现状行为（对照测试）；
- **开关对称**：`LLM_FAILOVER_ENABLED=false` 逐字节现状（would_failover 日志除外）；回滚仅配置级；
- **测试先行**：分类矩阵/三态迁移/代理语义/结构化降级四组测试红→绿可追溯。

🟡 优化建议项（不阻塞合并，登记issue后续迭代）
- 按厂商维度配额统计与成本报表；
- tenacity 指数退避收敛（L3 一并）；
- 告警系统正式接入；
- 探测策略增强（周期性主动健康巡检而非仅熔断后探测）。

## 上线步骤
1. 合入前置：单测全绿 + 集成（熔断切换回切）通过 + 兼容对照一致 + `check_layering` 通过；
2. 发布（默认 `LLM_FAILOVER_ENABLED=false` 观察模式）：启动探活事件核对候选准入；
3. 观察期 ≥3 天：`would_failover` 事件量/误判率核对（重点：无 429 误报为可切换）；
4. 开启切换（配置变更，无发布；多实例逐台滚动开启，Redis 共享态保证跨实例一致）：`llm_failover`/`llm_circuit_*` 事件与 `/user/llm-status` 监控；
5. e2e 故障演练收尾：主模型名改错演练三链路 + 恢复回切验证（DRILL 式记录）；
6. 异常回滚：开关 false（秒级）；连续异常 revert 代码（兼容回退兜底）。

## 方案备注
- 排期：分类器+注册表+代理包装（L1，~1 天）→ 结构化封装+探活+端点+集成（L2，~2 天）→ e2e 演练与观察期（0.5 天 + 3 天观察）；
- 与 prod-arch-refactor 衔接：计量/统一响应/集中配置/`data/redis_client.py` 直接复用；代理包装构建于 T19 懒代理之上；多实例共享态为 2026-11-03 评审新增要求（原单实例口径已废弃）；
- 与 agent-private-memory 无耦合（折叠调用经代理自动获得容灾）；
- L3（小模型分工+规则兜底）待本变更稳定一个周期后另立。


