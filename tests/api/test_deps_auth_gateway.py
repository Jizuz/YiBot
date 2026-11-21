"""unify-gateway（任务13红）：get_current_user 双源身份（spec: access-auth delta）。

- 网关来源：X-User-Id 头（网关剥离外部伪造后注入）+ 信任开关 → 采纳网关身份；
- 复核仍执行：Authorization（网关透传）本地验签 + jti 黑名单（吊销即时性）+ DB 禁用；
- 身份一致性：网关头与 token 的 uid 不一致 → 拒绝；
- 开关关闭 / 无头：走原本地全量验签路径（直连开发兜底，行为不变）。
"""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.security import HTTPAuthorizationCredentials

from api.deps import auth as deps_auth
from api.responses import BIZ_CODE
from core import security
from data.redis_client import close_redis, init_redis
from data.mysql import user_repository


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-access-secret")
    monkeypatch.setenv("JWT_REFRESH_SECRET", "test-refresh-secret")
    monkeypatch.setenv("TRUST_GATEWAY_IDENTITY", "true")
    security.get_settings.cache_clear()
    deps_auth_get_settings_clear()
    yield
    security.get_settings.cache_clear()
    deps_auth_get_settings_clear()
    close_redis()


def deps_auth_get_settings_clear():
    from config.settings import get_settings

    get_settings.cache_clear()


@pytest.fixture
def redis_client():
    return init_redis(fake=True)


def make_request(headers=None, redis=None, query_user_id=None):
    return SimpleNamespace(
        headers=headers or {},
        query_params={"get": lambda k, d=None: query_user_id if k == "user_id" else d},
        app=SimpleNamespace(state=SimpleNamespace(redis=redis)),
    )


def issue(uid=42, mobile="13800000001"):
    return security.issue_access_only(uid, mobile, "user")


def bearer(token):
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


@pytest.fixture
def no_disabled_user(monkeypatch):
    """DB 禁用复核：默认查无此用户（user=None → 放行）。"""
    monkeypatch.setattr(user_repository, "query_user", lambda db, uid: None)
    monkeypatch.setattr(
        user_repository, "query_user_by_mobile", lambda db, mobile: None)


def call(request, credentials, db=None):
    return asyncio.run(deps_auth.get_current_user(request, credentials, db))


# ---------------- 网关来源采纳 ----------------

def test_gateway_identity_header_adopted(redis_client, no_disabled_user):
    token = issue(uid=42)
    req = make_request(
        headers={"X-User-Id": "42"}, redis=redis_client)
    identity = call(req, bearer(token))
    assert identity["uid"] == 42, "应采纳网关注入身份"
    assert identity["compat"] is False


def test_gateway_header_with_blacklisted_token_rejected(
        redis_client, no_disabled_user):
    """吊销即时性：网关无状态放行，复核层 jti 黑名单必须拒绝。"""
    token = issue(uid=42)
    payload = security._decode(token, security.TOKEN_TYPE_ACCESS)
    asyncio.run(
        redis_client.set(security.deny_key(payload["jti"]), "1", ex=3000))

    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    with pytest.raises(Exception) as exc_info:
        call(req, bearer(token))
    assert getattr(exc_info.value, "code", None) == BIZ_CODE.TOKEN_REVOKED


def test_gateway_header_disabled_user_rejected(
        redis_client, monkeypatch):
    """封号即时性：DB 禁用复核在采纳路径仍执行。"""
    token = issue(uid=42)
    disabled_user = SimpleNamespace(disabled=True)
    monkeypatch.setattr(
        user_repository, "query_user", lambda db, uid: disabled_user)
    monkeypatch.setattr(
        user_repository, "query_user_by_mobile", lambda db, m: None)

    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    with pytest.raises(Exception) as exc_info:
        call(req, bearer(token))
    assert getattr(exc_info.value, "code", None) == BIZ_CODE.TOKEN_INVALID


def test_gateway_header_mismatched_token_rejected(
        redis_client, no_disabled_user):
    """一致性防御：网关头与透传 token 的 uid 不一致 → 拒绝。"""
    token = issue(uid=43)
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    with pytest.raises(Exception):
        call(req, bearer(token))


# ---------------- 开关与本地兜底 ----------------

def test_trust_disabled_ignores_gateway_header(
        redis_client, no_disabled_user, monkeypatch):
    monkeypatch.setenv("TRUST_GATEWAY_IDENTITY", "false")
    from config.settings import get_settings

    get_settings.cache_clear()
    token = issue(uid=42)
    req = make_request(headers={"X-User-Id": "99"}, redis=redis_client)
    identity = call(req, bearer(token))
    assert identity["uid"] == 42, "开关关闭时身份以本地验签为准（回退模式）"


def test_no_header_local_path_unchanged(redis_client, no_disabled_user):
    """无网关头：走原全量本地验签（直连 8000 开发场景）。"""
    token = issue(uid=42)
    req = make_request(headers={}, redis=redis_client)
    identity = call(req, bearer(token))
    assert identity["uid"] == 42
    assert identity["mobile"] == "13800000001"


def test_gateway_header_without_token_adopts_with_warning(
        redis_client, no_disabled_user):
    """头在 + 无 token：采纳头身份（禁用复核仍执行；无 jti 可查记告警）。"""
    req = make_request(headers={"X-User-Id": "42"}, redis=redis_client)
    identity = call(req, None)
    assert identity["uid"] == 42, "头在 + 无令牌：按网关身份放行（告警另记）"
