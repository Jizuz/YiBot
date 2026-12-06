"""配额路由（T9 拆出，spec: llm-token-quota）。

剥离后 `/user/quota` 从鉴权路由中拆出到本模块——**前缀仍为 `/user`**，
响应结构 `data{date,used,quota,remaining}` 与入参**一字不改**（业务面零改动）。
"""

from datetime import date

from fastapi import APIRouter, Depends, Request

from api.deps.auth import get_current_user
from api.responses import ok
from config.settings import get_settings
from core import quota

router = APIRouter(prefix="/user", tags=["配额"])


def _request_redis(request: Request):
    from data.redis_client import get_redis

    return getattr(request.app.state, "redis", None) or get_redis()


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
