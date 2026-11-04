"""LLM 容灾状态管理端点（llm-failover T7，spec: llm-failover）。

GET /user/llm-status：当前主 / 各候选健康 / 熔断状态（挂既有鉴权；
响应不含任何密钥——CR 密钥红线）。
"""

from fastapi import APIRouter, Depends

from api.deps.auth import get_current_user
from api.responses import ok
from model.failover import get_registry

router = APIRouter(prefix="/user", tags=["LLM容灾"])


@router.get("/llm-status")
async def llm_status(current=Depends(get_current_user)):
    """LLM 候选链状态查询（enabled / current / providers 快照）。"""
    registry = get_registry()
    return ok({
        "enabled": registry.enabled,
        "current": await registry.current_name(),
        "providers": await registry.snapshot(),
    })
