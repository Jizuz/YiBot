"""core/security：用户中心签发的令牌在 YiBot 侧复核（task 7.1 / 7.3 / 7.5 / 7.7）。

剥离后的职责边界（design D2 / D4）：

- **签发归用户中心**——YiBot 不再持有任何签发密钥，私钥面收敛到用户中心；
- **YiBot 只做复核**——RS256 公钥验签 + jti 黑名单吊销复核；
- **claims 消费契约零变化**——sub/uid/mobile/role/scopes/type/jti 一字不改。

覆盖矩阵：验签成功 / 签名无效 / 过期 / 算法越权（HS256）/ 黑名单吊销 /
JWKS 缓存与 kid 轮换 / 静态公钥路径 / 配置项不再要求 JWT_SECRET。
"""

import asyncio
import json
import time

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from core import security
from core.biz_codes import BIZ_CODE
from data.redis_client import close_redis, init_redis


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """每个用例独立配置：无签发密钥，公钥由用例显式注入。"""
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("JWT_REFRESH_SECRET", raising=False)
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", "")
    monkeypatch.setenv("USER_CENTER_JWKS_URL", "")
    security.get_settings.cache_clear()
    security.reset_jwks_cache()
    yield
    security.get_settings.cache_clear()
    security.reset_jwks_cache()
    close_redis()


@pytest.fixture
def redis_client():
    return init_redis(fake=True)


@pytest.fixture
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pem(private_key) -> str:
    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")


def _jwk(private_key, kid: str) -> dict:
    jwk = json.loads(pyjwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return jwk


def _claims(**overrides) -> dict:
    now = int(time.time())
    payload = {
        "sub": "42",
        "uid": "42",
        "mobile": "13800000001",
        "role": "user",
        "scopes": ["weather:*:read", "rights:42:read", "kb:*:read"],
        "type": "access",
        "jti": "jti-0001",
        "iat": now,
        "exp": now + 1800,
    }
    payload.update(overrides)
    return payload


def _sign(private_key, payload: dict, kid: str = "kid-1") -> str:
    return pyjwt.encode(
        payload, private_key, algorithm="RS256", headers={"kid": kid}
    )


# ---------------- 验签主链路 ----------------

def test_rs256_token_verifies_and_exposes_claims(private_key, redis_client, monkeypatch):
    """RS256 令牌验签通过，并解出既有消费契约的全部 claims。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    token = _sign(private_key, _claims())

    payload = asyncio.run(security.verify_access(token, redis_client))

    assert payload["sub"] == "42"
    assert payload["uid"] == "42"
    assert payload["mobile"] == "13800000001"
    assert payload["role"] == "user"
    assert payload["scopes"] == ["weather:*:read", "rights:42:read", "kb:*:read"]
    assert payload["type"] == "access"
    assert payload["jti"] == "jti-0001"


def test_invalid_signature_rejected(private_key, redis_client, monkeypatch):
    """签名无效（用另一把私钥签）→ TOKEN_INVALID。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _sign(other, _claims())

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(token, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_INVALID


def test_tampered_token_rejected(private_key, redis_client, monkeypatch):
    """篡改载荷 → TOKEN_INVALID。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    token = _sign(private_key, _claims())
    tampered = token[:-6] + "XXXXXX"

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(tampered, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_INVALID


def test_expired_token_rejected(private_key, redis_client, monkeypatch):
    """过期令牌 → TOKEN_EXPIRED。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    now = int(time.time())
    token = _sign(private_key, _claims(iat=now - 7200, exp=now - 3600))

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(token, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_EXPIRED


def test_hs256_token_rejected(private_key, redis_client, monkeypatch):
    """算法不在白名单（HS256）→ TOKEN_INVALID（算法混淆防护）。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    forged = pyjwt.encode(_claims(), "shared-secret", algorithm="HS256")

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(forged, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_INVALID


def test_refresh_like_token_type_rejected(private_key, redis_client, monkeypatch):
    """type 非 access 的令牌 → TOKEN_INVALID。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    token = _sign(private_key, _claims(type="refresh"))

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(token, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_INVALID


# ---------------- 黑名单吊销复核 ----------------

def test_revoked_token_rejected(private_key, redis_client, monkeypatch):
    """已吊销（auth:deny:{jti}）令牌 → TOKEN_REVOKED。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    token = _sign(private_key, _claims())

    async def _revoke():
        await redis_client.set(security.deny_key("jti-0001"), "1", ex=60)

    asyncio.run(_revoke())
    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(token, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_REVOKED


def test_not_revoked_token_passes(private_key, redis_client, monkeypatch):
    """未吊销令牌复核通过。"""
    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", _pem(private_key))
    token = _sign(private_key, _claims())

    payload = asyncio.run(security.verify_access(token, redis_client))
    assert payload["jti"] == "jti-0001"


def test_deny_key_name_unchanged():
    """吊销黑名单键名零改动（与用户中心 Redis 键空间一致）。"""
    assert security.deny_key("abc") == "auth:deny:abc"


# ---------------- JWKS 缓存与 kid 轮换 ----------------

def test_jwks_is_cached_and_not_refetched(private_key, redis_client, monkeypatch):
    """JWKS 拉取一次即缓存——复核链路不打爆用户中心。"""
    calls = []

    def fake_fetch(url):
        calls.append(url)
        return {"keys": [_jwk(private_key, "kid-1")]}

    monkeypatch.setattr(security, "fetch_jwks", fake_fetch)
    monkeypatch.setenv("USER_CENTER_JWKS_URL", "http://user-center/.well-known/jwks.json")
    token = _sign(private_key, _claims())

    asyncio.run(security.verify_access(token, redis_client))
    asyncio.run(security.verify_access(token, redis_client))
    asyncio.run(security.verify_access(token, redis_client))

    assert len(calls) == 1, "缓存生效，不重复拉取"


def test_jwks_kid_rotation_accepts_new_and_old_keys(private_key, redis_client, monkeypatch):
    """轮换后：新 kid 的令牌可验签；轮换前的旧 kid 令牌在有效期内仍可验签。"""
    old_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    state = {"keys": [_jwk(old_key, "kid-old")]}

    def fake_fetch(url):
        return {"keys": state["keys"]}

    monkeypatch.setattr(security, "fetch_jwks", fake_fetch)
    monkeypatch.setenv("USER_CENTER_JWKS_URL", "http://user-center/.well-known/jwks.json")

    old_token = _sign(old_key, _claims(jti="jti-old"), kid="kid-old")
    asyncio.run(security.verify_access(old_token, redis_client))

    # 轮换：JWKS 追加新 kid（旧 kid 仍在有效期内并存）
    state["keys"] = [_jwk(old_key, "kid-old"), _jwk(new_key, "kid-new")]
    new_token = _sign(new_key, _claims(jti="jti-new"), kid="kid-new")

    payload_new = asyncio.run(security.verify_access(new_token, redis_client))
    assert payload_new["jti"] == "jti-new"
    payload_old = asyncio.run(security.verify_access(old_token, redis_client))
    assert payload_old["jti"] == "jti-old", "轮换前的旧令牌在有效期内仍可验签"


def test_jwks_unknown_kid_rejected(private_key, redis_client, monkeypatch):
    """kid 既不在 JWKS 也拉不到 → TOKEN_INVALID。"""

    def fake_fetch(url):
        return {"keys": [_jwk(private_key, "kid-1")]}

    monkeypatch.setattr(security, "fetch_jwks", fake_fetch)
    monkeypatch.setenv("USER_CENTER_JWKS_URL", "http://user-center/.well-known/jwks.json")
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _sign(other, _claims(), kid="kid-unknown")

    with pytest.raises(security.SecurityError) as exc_info:
        asyncio.run(security.verify_access(token, redis_client))
    assert exc_info.value.code == BIZ_CODE.TOKEN_INVALID


# ---------------- 配置项 ----------------

def test_jwt_secret_no_longer_required():
    """签发密钥不再是必需配置——YiBot 只验不签。"""
    settings = security.get_settings()
    assert settings.USER_CENTER_JWKS_URL == ""
    assert settings.USER_CENTER_JWT_PUBLIC_KEY == ""
    assert not hasattr(settings, "JWT_SECRET")
    assert not hasattr(settings, "JWT_REFRESH_SECRET")
