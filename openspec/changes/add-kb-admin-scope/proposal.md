# Proposal

## Why

DubheHub 的知识库管理面（列表 / 编辑 / 软删 / 恢复 / 重建索引）已实现，
其写操作要求调用方令牌携带 `kb:{业务域}:write` scope（网关把令牌 scopes
原样注入 `X-User-Scopes`，引擎侧按「scope ∩ 可见范围」判定）。

但**用户中心目前无法签出这个 scope**：`core/security.build_user_scopes`
返回的 scope 集合是固定的五项（weather / rights / store / kb 只读），
且 `role` 参数**从未被使用**——系统里根本没有「谁是知识库管理员」的概念
（全库检索 admin / 管理员 / superuser 均无匹配）。

结果：Chatte 前端用用户令牌调管理面 → 网关注入的 scopes 里没有写 scope →
引擎一律 403。功能侧还差最后一米。

## What Changes

- **引入「知识库管理员」标记**：用户表新增 `kb_admin` 列（默认 0，存量用户一律非管理员）；
- **管理员的用户令牌携带 `kb:*:write`**：签发与续期两条路径都带上，
  保证 access 令牌过期后续期不会把写权限丢掉；
- **授权粒度**：scope 侧给「全部业务域」的写授权，
  **具体能管哪些业务域仍由 RAG 引擎的授权映射（可见范围）决定**——
  两道闸门是「与」的关系，读写分离不被破坏；
- **迁移脚本**：新增 `scripts/migrate_kb_admin.py`（幂等、可重复执行），
  不动 alembic 链（链上 `0002_drop_password` 是「备而不发」状态，追加版本会连带触发它）。

## Capabilities

### New Capabilities

- `kb-admin-scope`: 知识库管理员的用户令牌携带知识库写授权 scope 的契约。

### Modified Capabilities

- 无（`gateway-identity` 能力在 `unify-gateway` 变更中，本变更不改动其既有要求）。

## Impact

- **代码**：`core/security.py`（scope 构造与签发/续期）、`api/routes/auth.py`
  （登录与续期带出管理员标记）、`data/mysql/models/user.py`（新列）；
- **脚本**：`scripts/migrate_kb_admin.py`（加列，幂等）；
- **数据**：用户表加一列 `kb_admin`，默认 0；
- **兼容性**：登录响应结构不变；access 令牌的既有 claims 不变，仅 scopes 集合可能多一项；
  存量用户行为不变（默认非管理员）。

## 明确不在范围

- 不做管理员的管理界面与授权审批流（标记由运维/SQL 设置）；
- 不改 RAG 引擎侧的判定逻辑（引擎侧已就绪）；
- 不改网关的 scope 机制（DubheHub 侧已交付）；
- 不做「按业务域」的管理员细分（业务域粒度由引擎的授权映射承担）。
