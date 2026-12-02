# Tasks

> 实施遵循 **TDD 红绿**：先写红用例（确认失败），再写实现（确认转绿）。

## 1. 管理员标记与 scope 构造

- [x] 1.1 **【红】** 编写 `tests/core/test_security_gateway_align.py` 用例：管理员的 scopes 含 `kb:*:write`；非管理员不含；其余 scope 与既有完全一致
- [x] 1.2 实现 `build_user_scopes(uid, role, kb_admin=False)` 与 `User.kb_admin` 列（验证：1.1 用例转绿）

## 2. 签发与续期带出标记

- [x] 2.1 **【红】** 编写用例：管理员登录得到的 access 令牌含写 scope；非管理员不含
- [x] 2.2 实现登录路径带出 `user.kb_admin`（验证：2.1 用例转绿）
- [x] 2.3 **【红】** 编写用例：管理员续期后新令牌仍含写 scope；非管理员仍不含
- [x] 2.4 实现续期路径按 uid 取用户标记（验证：2.3 用例转绿）

## 3. 迁移与装配

- [x] 3.1 新增 `scripts/migrate_kb_admin.py`（幂等加列，不动 alembic 链）并在本地库执行（验证：脚本重复执行不报错，列存在）
- [x] 3.2 回归：既有鉴权与网关对齐用例全绿（验证：`pytest tests/core tests/api` 通过）
- [x] 3.3 全量回归：`pytest -q` → **326 passed**

## 4. 文档

- [x] 4.1 README 补录「知识库管理员」标记与写 scope 的关系、收权时效说明（验证：文档与实现一致）
