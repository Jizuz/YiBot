"""身份依赖：get_current_user（令牌复核 + AUTH_ENABLED 开关 + query 兼容通道）。

剥离后的职责边界（design D4）：

- **复核层只留「验签 + 黑名单」**——用户中心签发，YiBot 用 RS256 公钥验签，
  再查 jti 黑名单（`auth:deny:{jti}`）守吊销即时性；
- **不再查用户库**——封号/禁用的即时性由用户中心侧承担（吊销令牌 + 销毁会话），
  复核层不依赖用户表（用户表已随身份域剥离迁至用户中心）；
- 身份一律以令牌 uid 为准（query/body user_id 仅作过渡期兼容回退，且必须告警）；
- AUTH_ENABLED=false：止血放行（身份回退 query user_id，仍需携带）；
- AUTH_LEGACY_QUERY_COMPAT=false：兼容通道彻底下线。
"""

import logging

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from api.responses import BIZ_CODE, BizError
from core.security import SecurityError, verify_access
from data.redis_client import get_redis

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
        # 复核：透传令牌本地验签（RS256 公钥）+ jti 黑名单（网关无状态验签无吊销，
        # 即时性由本层守住）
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

    return {
        "uid": normalize_uid(payload.get("uid")),
        "mobile": payload.get("mobile"),
        "role": payload.get("role", "user"),
        "compat": False,
    }
