"""用户中心签发的令牌对齐网关身份契约（YiBot 消费侧）。

剥离后签发归用户中心，本文件从「签发侧断言」改为「消费侧断言」——
用一枚**用户中心风格**的令牌走完复核链路，断言网关消费的三要素齐备：

- `sub`（= uid 字符串）——网关鉴权主体；
- `exp`——有效期；
- `scopes`（数组）——网关按 scope 做行级判定。

既有 claims（uid / mobile / role / type / jti）一并保留——**消费契约零变化**。
"""

import asyncio

import pytest

from core import security
from data.redis_client import close_redis, init_redis


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from config.settings import get_settings

    monkeypatch.setenv("USER_CENTER_JWKS_URL", "")
    get_settings.cache_clear()
    security.get_settings.cache_clear()
    security.reset_jwks_cache()
    yield
    get_settings.cache_clear()
    security.reset_jwks_cache()
    close_redis()


@pytest.fixture
def redis_client():
    return init_redis(fake=True)


def test_token_carries_sub_and_scopes(redis_client, mint_token):
    """网关消费三要素齐备：sub（uid 字符串）+ exp + scopes（数组）。"""
    token = mint_token(uid=42)

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert payload["sub"] == "42", "sub 必须为 uid 字符串（网关消费）"
    assert "exp" in payload and payload["exp"] > 0
    assert isinstance(payload["scopes"], list)
    assert "rights:42:read" in payload["scopes"]
    assert "rights:42:write" in payload["scopes"]
    assert "kb:*:read" in payload["scopes"]


def test_legacy_claims_untouched(redis_client, mint_token):
    """既有 claims 全部保留：YiBot 复核层（type/jti）与业务（uid/mobile/role）零改动。"""
    token = mint_token(uid=42, mobile="13800000001", role="user")

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert payload["uid"] == "42"
    assert payload["mobile"] == "13800000001"
    assert payload["role"] == "user"
    assert payload["type"] == "access"
    assert payload["jti"]


def test_scopes_bound_to_uid(redis_client, mint_token):
    """权益类 scope 必须与用户绑定（行级数据权限前提）。"""
    token = mint_token(uid=10001002001)

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert "rights:10001002001:read" in payload["scopes"]
    assert "rights:10001002001:write" in payload["scopes"]
    assert "rights:42:read" not in payload["scopes"]


def test_no_write_scope_for_plain_user(redis_client, mint_token):
    """普通用户不得拿到知识库写授权（读写权限不得合并）。"""
    token = mint_token(uid=42)

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert "kb:*:write" not in payload["scopes"]
    assert "kb:*:read" in payload["scopes"]


def test_kb_admin_scope_is_carried_when_granted(redis_client, mint_token):
    """知识库管理员：授权集合含 kb:*:write（管理面可达）。"""
    token = mint_token(
        uid=42, scopes=["weather:*:read", "kb:*:read", "kb:*:write"]
    )

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert "kb:*:write" in payload["scopes"]
