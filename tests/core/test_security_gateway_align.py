"""unify-gateway（任务12红）：access 签发对齐网关身份契约。

- access 新增 sub（=uid 字符串）与 scopes（按用户身份生成的网关权限声明）；
- 既有 claims（uid/mobile/role/type/jti）保留——YiBot 复核层消费，行为不变；
- 登录响应结构不变（前端无感）；refresh 体系不变（不经网关）；
- 网关视角契约：token 以 JWT_SECRET（部署侧注入根密钥 K）HS256 签发，
  网关仅消费 sub/exp/scopes（jwt_scope_auth.lua 验签兼容）。
"""

import asyncio

import jwt as pyjwt
import pytest

from core import security
from data.redis_client import close_redis, init_redis


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-access-secret")
    monkeypatch.setenv("JWT_REFRESH_SECRET", "test-refresh-secret")
    security.get_settings.cache_clear()
    yield
    security.get_settings.cache_clear()
    close_redis()


@pytest.fixture
def redis_client():
    return init_redis(fake=True)


def _issue(redis_client, **kwargs):
    return asyncio.run(
        security.issue_token_pair(42, "13800000001", "user", redis_client, **kwargs)
    )


# ---------------- scopes 模板 ----------------

def test_build_user_scopes_template():
    scopes = security.build_user_scopes(10001002001, "user")
    assert scopes == [
        "weather:*:read",
        "rights:10001002001:read",
        "rights:10001002001:write",
        "store:*:read",
        "kb:*:read",
    ]


def test_build_user_scopes_kb_admin_adds_write_scope():
    """知识库管理员：追加知识库写授权 scope（管理面可达）。"""
    scopes = security.build_user_scopes(10001002001, "user", kb_admin=True)
    assert "kb:*:write" in scopes
    assert "kb:*:read" in scopes, "只读 scope 保留"
    assert set(scopes) - {"kb:*:write"} == {
        "weather:*:read",
        "rights:10001002001:read",
        "rights:10001002001:write",
        "store:*:read",
        "kb:*:read",
    }, "除写授权外，既有 scope 与非管理员完全一致"


def test_build_user_scopes_non_admin_has_no_write_scope():
    """非管理员：不得拿到知识库写授权（读写权限不得合并）。"""
    scopes = security.build_user_scopes(10001002001, "user")
    assert "kb:*:write" not in scopes


def test_build_user_scopes_binds_uid():
    a = security.build_user_scopes(1, "user")
    b = security.build_user_scopes(2, "user")
    assert "rights:1:read" in a and "rights:2:read" in b
    assert a != b, "scopes 必须与用户绑定（行级数据权限前提）"


# ---------------- access claims 对齐 ----------------

def test_kb_admin_access_token_carries_write_scope(redis_client):
    """管理员签发的 access 令牌携带写 scope（网关会原样注入 X-User-Scopes）。"""
    pair = _issue(redis_client, kb_admin=True)
    payload = asyncio.run(
        security.verify_access(pair["access_token"], redis_client))
    assert "kb:*:write" in payload["scopes"]


def test_non_admin_access_token_has_no_write_scope(redis_client):
    pair = _issue(redis_client)
    payload = asyncio.run(
        security.verify_access(pair["access_token"], redis_client))
    assert "kb:*:write" not in payload["scopes"]


def test_access_token_carries_sub_and_scopes(redis_client):
    pair = _issue(redis_client)
    payload = asyncio.run(
        security.verify_access(pair["access_token"], redis_client))
    assert payload["sub"] == "42", "sub 必须为 uid 字符串（网关消费）"
    assert isinstance(payload["scopes"], list)
    assert "rights:42:read" in payload["scopes"]
    assert "rights:42:write" in payload["scopes"]
    assert "kb:*:read" in payload["scopes"]


def test_legacy_claims_untouched(redis_client):
    """既有 claims 全部保留：YiBot 复核层（type/jti）与业务（uid/mobile/role）零改动。"""
    pair = _issue(redis_client)
    payload = asyncio.run(
        security.verify_access(pair["access_token"], redis_client))
    assert payload["uid"] == 42
    assert payload["mobile"] == "13800000001"
    assert payload["role"] == "user"
    assert payload["type"] == "access"
    assert payload["jti"]


def test_login_response_structure_unchanged(redis_client):
    """登录/续期响应字段完全不变（Chatte 前端无感）。

    注：issue_token_pair 返回的 _refresh_* 为内部字段（登出 revoke 用），
    路由层不序列化到响应——此处断言外部字段全集仍在。
    """
    pair = _issue(redis_client)
    assert {
        "access_token", "refresh_token", "token_type",
        "expires_in", "refresh_granted",
    } <= set(pair.keys())
    assert pair["token_type"] == "bearer"
    assert pair["expires_in"] == 30 * 60


def test_refresh_token_has_no_gateway_claims(redis_client):
    """refresh 体系不动：无 sub/scopes（不经网关验签）。"""
    pair = _issue(redis_client)
    payload = pyjwt.decode(
        pair["refresh_token"], "test-refresh-secret", algorithms=["HS256"])
    assert "sub" not in payload
    assert "scopes" not in payload
    assert payload["uid"] == 42


# ---------------- 网关验签视角 ----------------

def test_gateway_contract_verifiable_with_secret():
    """网关视角：HS256(JWT_SECRET) 可解出 sub/exp/scopes（三要素齐备）。"""
    token = security.issue_access_only(42, "13800000001", "user")
    payload = pyjwt.decode(
        token, "test-access-secret", algorithms=["HS256"])
    assert payload["sub"] == "42"
    assert "exp" in payload
    assert isinstance(payload["scopes"], list) and payload["scopes"]


def test_access_only_issue_carries_gateway_claims():
    """Redis 降级路径（issue_access_only）同样对齐网关格式。"""
    token = security.issue_access_only(7, "13800000002", "user")
    payload = pyjwt.decode(
        token, "test-access-secret", algorithms=["HS256"])
    assert payload["sub"] == "7"
    assert "rights:7:read" in payload["scopes"]
