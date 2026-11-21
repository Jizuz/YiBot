"""身份依赖：get_current_user（T10：令牌校验 + AUTH_ENABLED 开关 + query 兼容通道）。

- 身份一律以令牌 uid 为准（query/body user_id 仅作过渡期兼容回退，且必须告警）；
- AUTH_ENABLED=false：止血放行（身份回退 query user_id，仍需携带）；
- AUTH_LEGACY_QUERY_COMPAT=false：兼容通道彻底下线。
"""

import logging

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.deps.db import get_db
from api.responses import BIZ_CODE, BizError
from core.security import SecurityError, verify_access
from data.redis_client import get_redis
from data.mysql import user_repository

logger = logging.getLogger("yibot.api.auth")

_bearer = HTTPBearer(auto_error=False)


def normalize_uid(raw):
    """uid 归一化：与 api/chat.py 既有逻辑一致（纯数字转 int，绑定 thread_id 格式）。"""
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return raw


def _legacy_identity(raw_user_id: str, reason: str) -> dict:
    logger.warning(
        "legacy query user_id used: %s（过渡期兼容通道，下线依赖此告警归零）",
        reason,
        extra={"event": "legacy_user_id_compat"},
    )
    return {
        "uid": normalize_uid(raw_user_id),
        "mobile": None,
        "role": "user",
        "compat": True,
    }


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db=Depends(get_db),
) -> dict:
    from config.settings import get_settings

    settings = get_settings()
    legacy_uid = request.query_params.get("user_id")

    if not settings.AUTH_ENABLED:
        # 止血开关：跳过令牌校验，身份仍需 query user_id 提供（无身份无法路由业务）
        if legacy_uid:
            return _legacy_identity(legacy_uid, "auth_disabled")
        raise BizError(BIZ_CODE.UNAUTHORIZED, "未登录")

    redis = getattr(request.app.state, "redis", None) or get_redis()

    # ---- unify-gateway：网关来源身份（X-User-Id 由网关剥离外部伪造后注入）----
    gateway_uid = request.headers.get("X-User-Id") if settings.TRUST_GATEWAY_IDENTITY else None
    if gateway_uid:
        adopted_uid = normalize_uid(gateway_uid)
        # 复核一：透传令牌本地验签 + jti 黑名单（网关无状态验签无吊销，即时性由本层守住）
        if credentials is not None:
            try:
                payload = await verify_access(credentials.credentials, redis)
            except SecurityError as exc:
                raise BizError(exc.code, exc.message) from exc
            token_uid = normalize_uid(payload.get("uid"))
            if token_uid != adopted_uid:
                # 一致性防御：网关头与令牌身份不一致（异常链路/攻击特征）→ 拒绝
                logger.warning(
                    "gateway identity mismatch: header=%s token=%s",
                    adopted_uid, token_uid,
                    extra={"event": "gateway_identity_mismatch"},
                )
                raise BizError(BIZ_CODE.TOKEN_INVALID, "令牌无效")
            token_payload = payload
        else:
            # 头在 + 无令牌：无法执行吊销复核（无 jti），告警后按网关身份放行
            logger.warning(
                "gateway identity without token: uid=%s（无令牌可复核吊销状态）",
                adopted_uid,
                extra={"event": "gateway_identity_no_token"},
            )
            token_payload = {}
        # 复核二：DB 禁用（30min 窗口内封号即时生效）
        user = user_repository.query_user(db, adopted_uid) \
            if isinstance(adopted_uid, int) else None
        if user is not None and user.disabled:
            raise BizError(BIZ_CODE.TOKEN_INVALID, "令牌无效")
        return {
            "uid": adopted_uid,
            "mobile": token_payload.get("mobile"),
            "role": token_payload.get("role", "user"),
            "compat": False,
        }

    if credentials is None:
        if settings.AUTH_LEGACY_QUERY_COMPAT and legacy_uid:
            return _legacy_identity(legacy_uid, "no_token")
        raise BizError(BIZ_CODE.UNAUTHORIZED, "未登录")

    try:
        payload = await verify_access(credentials.credentials, redis)
    except SecurityError as exc:
        raise BizError(exc.code, exc.message) from exc

    uid = normalize_uid(payload.get("uid"))
    # JWT 30min 窗口内的禁用即时生效：复核用户状态
    user = user_repository.query_user(db, uid) if isinstance(uid, int) else None
    if user is None and isinstance(uid, str):
        user = user_repository.query_user_by_mobile(db, payload.get("mobile", ""))
    if user is not None and user.disabled:
        raise BizError(BIZ_CODE.TOKEN_INVALID, "令牌无效")

    return {
        "uid": uid,
        "mobile": payload.get("mobile"),
        "role": payload.get("role", "user"),
        "compat": False,
    }

