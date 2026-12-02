"""鉴权路由（T9，spec: access-auth / design: 接口契约）。"""

import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request

from api.deps.auth import get_current_user
from api.deps.db import get_db
from api.responses import BIZ_CODE, BizError, ok
from config.settings import get_settings
from core import quota
from core import security
from core.security import SecurityError
from schemas.auth_schema import LoginIn, LogoutIn, RefreshIn

logger = logging.getLogger("yibot.api.routes.auth")

router = APIRouter(prefix="/user", tags=["鉴权"])


def _request_redis(request: Request):
    return getattr(request.app.state, "redis", None) or security.get_redis()


def _kb_admin_of_refresh(db, refresh_token: str) -> bool:
    """按 refresh 令牌里的 uid 取用户的知识库管理员标记。"""
    uid = security.decode_refresh_uid(refresh_token)
    if uid is None:
        return False
    from data.mysql import user_repository

    try:
        user = user_repository.query_user(db, uid)
    except Exception:  # noqa: BLE001 - 取不到按非管理员处理（fail-safe）
        logger.warning("kb_admin lookup failed: uid=%s", uid, exc_info=True)
        return False
    return bool(getattr(user, "kb_admin", 0)) if user else False


def _user_info(user) -> dict:
    return {
        "uid": user.id,
        "name": user.name,
        "mobile": user.mobile,
        "role": "user",
    }


@router.post("/login")
async def login(body: LoginIn, request: Request, db=Depends(get_db)):
    """登录（登录即注册）：双令牌颁发；Redis 白名单写失败时降级仅发 access。"""
    from data.mysql import user_repository

    user = user_repository.authenticate(db, body.mobile, body.password)
    if user is None:
        existing = user_repository.query_user_by_mobile(db, body.mobile)
        if existing is None:
            user = user_repository.create_user_hashed(
                db, mobile=body.mobile, password=body.password
            )
            logger.info(
                "login auto-register", extra={"event": "auto_register", "uid": user.id}
            )
        else:
            # 存在但密码错误/禁用：统一口径，不区分原因（防撞库探测）
            raise BizError(BIZ_CODE.BAD_CREDENTIALS, "手机号或密码错误")

    redis = _request_redis(request)
    try:
        pair = await security.issue_token_pair(
            user.id, user.mobile, "user", redis,
            kb_admin=bool(getattr(user, "kb_admin", 0)),
        )
    except Exception as exc:  # noqa: BLE001 - Redis 抖动不阻断登录（design 降级）
        logger.warning(
            "refresh whitelist write failed, degrade to access-only: %s",
            exc,
            extra={"event": "login_degrade", "uid": user.id},
        )
        token = security.issue_access_only(
            user.id, user.mobile, "user",
            kb_admin=bool(getattr(user, "kb_admin", 0)),
        )
        return ok({
            "access_token": token,
            "refresh_token": "",
            "token_type": "bearer",
            "expires_in": get_settings().JWT_ACCESS_TTL_MIN * 60,
            "refresh_granted": False,
            "user": _user_info(user),
        })

    pair.pop("_refresh_jti", None)
    pair.pop("_refresh_exp", None)
    pair["user"] = _user_info(user)
    return ok(pair)


@router.post("/token/refresh")
async def refresh_token(body: RefreshIn, request: Request, db=Depends(get_db)):
    """续期：refresh 白名单原子轮换（单次有效）。"""
    redis = _request_redis(request)
    # 知识库管理员标记按当前用户记录取：改标记后下次续期即生效，
    # 不必等旧的 access 令牌过期（scope 在签发时固化）
    kb_admin = _kb_admin_of_refresh(db, body.refresh_token)
    try:
        pair = await security.rotate_refresh(
            body.refresh_token, redis, mobile="", role="user", kb_admin=kb_admin
        )
    except SecurityError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
    pair.pop("_refresh_jti", None)
    pair.pop("_refresh_exp", None)
    pair.pop("user", None)
    return ok(pair)


@router.post("/logout")
async def logout(
    body: LogoutIn,
    request: Request,
    current=Depends(get_current_user),
):
    """登出：access 入黑名单 + refresh 白名单删除。"""
    from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

    credentials: HTTPAuthorizationCredentials | None = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials=auth_header[7:]
        )
    token = credentials.credentials if credentials else None
    redis = _request_redis(request)
    await security.revoke_tokens(token, body.refresh_token, redis)
    return ok(None, msg="已登出")


@router.get("/quota")
async def quota_query(request: Request, current=Depends(get_current_user)):
    """当日配额查询（真实计量数据，spec: llm-token-quota）。"""
    settings = get_settings()
    redis = _request_redis(request)
    used, quota_value, remaining = await quota.get_usage(
        redis, current["uid"], settings.LLM_DAILY_TOKEN_QUOTA
    )
    return ok({
        "date": date.today().isoformat(),
        "used": used,
        "quota": quota_value,
        "remaining": remaining,
    })


# 兼容引用（BIZ_CODE 供异常处理器映射使用，保留显式导入便于阅读）
_ = BIZ_CODE
