"""复核层瘦身与保留面回归（task 8.1 / 8.3；design D4）。

- **复核层只留「验签 + 黑名单」**——不再查询用户库（用户表已随身份域迁至用户中心）；
- 保留面语义零变化：三个开关（AUTH_ENABLED / TRUST_GATEWAY_IDENTITY /
  AUTH_LEGACY_QUERY_COMPAT）+ 网关头与令牌身份一致性防御。
"""

import asyncio
import pathlib
from types import SimpleNamespace

import pytest
from fastapi.security import HTTPAuthorizationCredentials

from api.deps import auth as deps_auth
from api.responses import BIZ_CODE
from core import security
from data.redis_client import close_redis, init_redis


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("TRUST_GATEWAY_IDENTITY", "true")
    security.get_settings.cache_clear()
    _clear_settings()
    yield
    security.get_settings.cache_clear()
    _clear_settings()
    close_redis()


def _clear_settings():
    from config.settings import get_settings

    get_settings.cache_clear()


@pytest.fixture
def redis_client():
    return init_redis(fake=True)


class _QueryParams:
    """最小 query 参���替身（只关心 user_id 过渡期通道）。"""

    def __init__(self, user_id=None):
        self._user_id = user_id

    def get(self, key, default=None):
        return self._user_id if key == "user_id" else default


def make_request(headers=None, redis=None, query_user_id=None):
    return SimpleNamespace(
        headers=headers or {},
        query_params=_QueryParams(query_user_id),
        app=SimpleNamespace(state=SimpleNamespace(redis=redis)),
    )


def bearer(token):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def call(request, credentials):
    return asyncio.run(deps_auth.get_current_user(request, credentials))


# ---------------- 复核层不依赖用户表 ----------------

def test_review_layer_does_not_import_user_repository():
    """复核层不依赖用户库——模块内不得出现 user_repository / DB 会话依赖。"""
    source = pathlib.Path("api/deps/auth.py").read_text(encoding="utf-8")
    assert "user_repository" not in source
    assert "data.mysql" not in source
    assert "get_db" not in source


def test_review_chain_works_without_user_table(redis_client, mint_token):
    """「删表」后复核链路仍工作：网关身份头采纳 → 本地验签 → 黑名单 → 身份。"""
    token = mint_token(uid=42)
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)

    identity = call(req, bearer(token))

    assert identity["uid"] == 42
    assert identity["mobile"] == "13800000001"
    assert identity["role"] == "user"
    assert identity["compat"] is False


# ---------------- 网关来源采纳 ----------------

def test_gateway_identity_header_adopted(redis_client, mint_token):
    token = mint_token(uid=42)
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    identity = call(req, bearer(token))
    assert identity["uid"] == 42, "应采纳网关注入身份"
    assert identity["compat"] is False


def test_gateway_header_with_blacklisted_token_rejected(redis_client, mint_token):
    """吊销即时性：网关无状态放行，复核层 jti 黑名单必须拒绝。"""
    token = mint_token(uid=42)
    payload = security._decode_access(token)
    asyncio.run(
        redis_client.set(security.deny_key(payload["jti"]), "1", ex=3000)
    )

    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    with pytest.raises(Exception) as exc_info:
        call(req, bearer(token))
    assert getattr(exc_info.value, "code", None) == BIZ_CODE.TOKEN_REVOKED


def test_gateway_header_mismatched_token_rejected(redis_client, mint_token):
    """一致性防御：网关头与透传 token 的 uid 不一致 → 拒绝。"""
    token = mint_token(uid=43)
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    with pytest.raises(Exception):
        call(req, bearer(token))


# ---------------- 开关与本地兜底 ----------------

def test_auth_disabled_falls_back_to_query_identity(redis_client, monkeypatch):
    """AUTH_ENABLED=false：止血放行（按 query user_id + 告警）。"""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    _clear_settings()
    req = make_request(query_user_id="42", redis=redis_client)

    identity = call(req, None)

    assert identity["uid"] == 42
    assert identity["compat"] is True


def test_auth_disabled_without_identity_rejected(redis_client, monkeypatch):
    """AUTH_ENABLED=false 且无任何身份 → 拒绝。"""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    _clear_settings()
    req = make_request(redis=redis_client)

    with pytest.raises(Exception) as exc_info:
        call(req, None)
    assert getattr(exc_info.value, "code", None) == BIZ_CODE.UNAUTHORIZED


def test_trust_disabled_ignores_gateway_header(redis_client, mint_token, monkeypatch):
    """TRUST_GATEWAY_IDENTITY=false：走本地全量验签，身份以令牌为准。"""
    monkeypatch.setenv("TRUST_GATEWAY_IDENTITY", "false")
    _clear_settings()
    token = mint_token(uid=42)
    req = make_request(headers={"X-User-Id": "99"}, redis=redis_client)

    identity = call(req, bearer(token))

    assert identity["uid"] == 42, "开关关闭时身份以本地验签为准（回退模式）"


def test_no_header_local_path_unchanged(redis_client, mint_token):
    """无网关头：走本地全量验签（直连 8000 开发场景）。"""
    token = mint_token(uid=42)
    req = make_request(headers={}, redis=redis_client)

    identity = call(req, bearer(token))

    assert identity["uid"] == 42
    assert identity["mobile"] == "13800000001"


def test_legacy_query_compat_disabled_rejects(redis_client, monkeypatch):
    """AUTH_LEGACY_QUERY_COMPAT=false：无令牌时彻底拒绝（不回落 query 身份）。"""
    monkeypatch.setenv("AUTH_LEGACY_QUERY_COMPAT", "false")
    _clear_settings()
    req = make_request(query_user_id="42", redis=redis_client)

    with pytest.raises(Exception) as exc_info:
        call(req, None)
    assert getattr(exc_info.value, "code", None) == BIZ_CODE.UNAUTHORIZED


def test_legacy_query_compat_enabled_keeps_fallback(redis_client, monkeypatch):
    """AUTH_LEGACY_QUERY_COMPAT=true：无令牌时按 query 身份放行（过渡期通道）。"""
    monkeypatch.setenv("AUTH_LEGACY_QUERY_COMPAT", "true")
    _clear_settings()
    req = make_request(query_user_id="42", redis=redis_client)

    identity = call(req, None)

    assert identity["uid"] == 42
    assert identity["compat"] is True


def test_gateway_header_without_token_adopts_with_warning(redis_client):
    """头在 + 无 token：采纳头身份（无 jti 可查吊销状态，记告警）。"""
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)

    identity = call(req, None)

    assert identity["uid"] == 42, "头在 + 无令牌：按网关身份放行（告警另记）"
