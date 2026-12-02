# kb-admin-scope Specification

## Purpose

定义「知识库管理员」这一身份在用户令牌上的表达：管理员的用户令牌必须携带
知识库写授权 scope，使知识库管理面（编辑 / 软删 / 恢复 / 重建索引）可达；
非管理员令牌不得携带该 scope，避免读写权限被合并。

## ADDED Requirements

### Requirement: 知识库管理员的用户令牌携带写授权 scope

系统 SHALL 在为知识库管理员签发 access 令牌时，在 scope 集合中加入知识库写授权 scope。
系统 SHALL NOT 为非管理员签发该 scope。

#### Scenario: 管理员登录获得写授权 scope

- **WHEN** 一个被标记为知识库管理员的用户登录
- **THEN** 其 access 令牌的 scopes 含知识库写授权 scope

#### Scenario: 普通用户不获得写授权 scope

- **WHEN** 一个未被标记为知识库管理员的用户登录
- **THEN** 其 access 令牌的 scopes 不含知识库写授权 scope

#### Scenario: 既有 scope 不受影响

- **WHEN** 为知识库管理员签发令牌
- **THEN** 其余既有 scope 与非管理员完全一致

### Requirement: 续期后的令牌与首次签发一致

系统 SHALL 在续期签发新 access 令牌时，沿用该用户的知识库管理员标记，
使管理员不会因令牌过期而丢失写授权。

#### Scenario: 管理员续期仍持有写授权 scope

- **WHEN** 一个知识库管理员用 refresh 令牌续期
- **THEN** 新签发的 access 令牌仍含知识库写授权 scope

#### Scenario: 非管理员续期仍不含写授权 scope

- **WHEN** 一个非管理员用 refresh 令牌续期
- **THEN** 新签发的 access 令牌不含该 scope

### Requirement: 管理员标记的持久化与默认安全

系统 SHALL 持久化用户的知识库管理员标记，存量用户与未标记用户 SHALL 默认不是管理员。
标记的变更 SHALL 在下一次签发令牌时生效。

#### Scenario: 存量用户默认不是管理员

- **WHEN** 系统读取一个没有管理员标记的存量用户
- **THEN** 该用户被判定为非管理员

#### Scenario: 标记变更在下次签发生效

- **WHEN** 用户被标记为管理员后重新登录
- **THEN** 其新令牌含写授权 scope
