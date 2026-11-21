"""OpenAI 兼容流式端点（unify-gateway / spec: gateway-chat-stream）。

- POST /v1/chat/completions：messages 末条 user → question；X-Request-Id 跟踪
  （缺省生成）；配额前置拦截（超限 429 不进图）；图流式增量 →
  chat.completion.chunk 帧 + [DONE]（stream=false 返回 chat.completion JSON）；
- POST /v1/chat/cancel：幂等取消（取消活跃流的驱动任务；未知/已结束返回成功）。

流式粒度说明：chunk 来自图节点级增量（astream values 的 reply 前缀 diff），
网关零改写透传——token 级粒度由图内部 LLM 输出决定，本层不假设。
"""
import asyncio
import logging
import time
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from api.deps.auth import get_current_user
from api.responses import BizError, BIZ_CODE
from config.settings import get_settings
from core import quota
from core.quota import reset_meter_uid, set_meter_uid
from data.redis_client import get_redis

logger = logging.getLogger("yibot.api.openai_compat")

router = APIRouter(prefix="/v1", tags=["OpenAI 兼容对话"])

# 活跃流注册表：request_id → 驱动该流生成的 asyncio.Task（取消寻址）
_ACTIVE_STREAMS: dict[str, asyncio.Task] = {}


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = "yibot"
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = True


class CancelRequest(BaseModel):
    request_id: str


def _last_user_question(messages: list[ChatMessage]) -> str:
    for msg in reversed(messages):
        if msg.role == "user" and msg.content.strip():
            return msg.content.strip()
    raise BizError(BIZ_CODE.TOKEN_INVALID, "messages 中缺少有效的用户消息")


def _chunk_frame(request_id: str, delta: str) -> dict:
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "yibot",
        "choices": [{"index": 0, "delta": {"content": delta}, "finish_reason": None}],
    }


def _completion_payload(request_id: str, content: str) -> dict:
    return {
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "yibot",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
        }],
    }


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    current=Depends(get_current_user),
):
    uid = current["uid"]
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
    settings = get_settings()
    redis = getattr(request.app.state, "redis", None) or get_redis()

    # ---- 配额前置拦截（spec: 进图之前，超限零推理成本）----
    if settings.QUOTA_ENFORCE:
        allowed, _used, _remaining = await quota.check(
            redis, uid, settings.LLM_DAILY_TOKEN_QUOTA)
        if not allowed:
            logger.info("quota blocked", extra={"event": "quota_blocked", "uid": uid})
            raise BizError(BIZ_CODE.QUOTA_EXCEEDED, "今日咨询额度已用尽")

    question = _last_user_question(body.messages)
    graph = request.app.state.graph

    async def run_graph():
        """驱动图执行（async generator：流式/非流式共用）。"""
        meter_token = set_meter_uid(uid)
        try:
            async for state in graph.astream(
                {"messages": [HumanMessage(content=question)]},
                config={"configurable": {"thread_id": f"openai-{request_id}"}},
                stream_mode="values",
            ):
                yield state
        finally:
            reset_meter_uid(meter_token)

    if not body.stream:
        states = []
        async for state in run_graph():
            states.append(state)
        reply = (states[-1] or {}).get("reply", "") if states else ""
        return _completion_payload(request_id, reply)

    async def generate():
        task = asyncio.current_task()
        _ACTIVE_STREAMS[request_id] = task
        last_reply = ""
        try:
            async for state in run_graph():
                reply = (state or {}).get("reply") or ""
                if reply.startswith(last_reply) and len(reply) > len(last_reply):
                    delta = reply[len(last_reply):]
                    last_reply = reply
                    yield f"data: {_json(_chunk_frame(request_id, delta))}\n\n"
            yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            logger.info("stream cancelled", extra={"event": "stream_cancelled",
                                                   "request_id": request_id})
            raise
        finally:
            _ACTIVE_STREAMS.pop(request_id, None)

    return StreamingResponse(generate(), media_type="text/event-stream")


def start_meter_report_if_enabled() -> None:
    """触发计量上报（任务 18 实装；此处为挂载点，失败静默）。"""
    try:
        start_meter_report()
    except Exception:  # noqa: BLE001 - 上报挂载点不得影响主流程
        pass


def _json(payload: dict) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False)


@router.post("/chat/cancel")
async def cancel_stream(body: CancelRequest, current=Depends(get_current_user)):
    """幂等取消：取消活跃流任务；未知/已结束返回成功（already=True）。"""
    task = _ACTIVE_STREAMS.pop(body.request_id, None)
    forwarded = False
    if task is not None and not task.done():
        task.cancel()
        forwarded = True
    logger.info("cancel api", extra={"event": "stream_cancel_api",
                                     "request_id": body.request_id})
    return {"ok": True, "already": task is None or task.done(),
            "forwarded": forwarded}
