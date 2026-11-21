"""Token 计量上报（unify-gateway / spec: gateway-identity 计量终态）。

本地入账成功后同步 HTTP 上报控制面（/internal/metering/report，
同日同源幂等累加），失败仅 ERROR 日志不阻断主流程——与本地计量
"失败不影响主流程"语义一致。开关 METERING_REPORT_ENABLED（默认开）。
"""
import logging
import os
from datetime import date

import httpx

logger = logging.getLogger("yibot.core.metering_report")

_ENABLED = True


def set_enabled(enabled: bool) -> None:
    """运行时开关（测试与紧急关闭用）。"""
    global _ENABLED
    _ENABLED = enabled


def _control_plane() -> tuple[str, str]:
    """运行时读取控制面配置（base, internal_token）——横切层不依赖 tools 层配置模块。"""
    base = os.getenv(
        "DUBHEHUB_CONTROL_PLANE_BASE", "http://127.0.0.1:18081").strip()
    token = os.getenv("DUBHEHUB_INTERNAL_TOKEN", "").strip()
    return base, token


def _client_factory(base_url: str, timeout: float) -> httpx.AsyncClient:
    """每请求独立短命客户端（上报频率低；避免共享 client 跨 event loop 绑定）。
    测试经 monkeypatch 替换本工厂注入 MockTransport。"""
    return httpx.AsyncClient(base_url=base_url, timeout=timeout)


async def report_usage(uid, tokens: int, day: date | None = None) -> None:
    """上报当日用量；任何失败静默（仅日志）。零用量跳过。"""
    control_plane, internal_token = _control_plane()
    if not _ENABLED or not control_plane or tokens <= 0:
        return
    body = {
        "uid": str(uid),
        "date": (day or date.today()).isoformat(),
        "tokens": int(tokens),
        "source": "yibot",
    }
    headers = {}
    if internal_token:
        headers["X-Internal-Token"] = internal_token
    try:
        async with _client_factory(control_plane, 5.0) as client:
            resp = await client.post(
                "/internal/metering/report", json=body, headers=headers)
        if resp.status_code != 200:
            logger.error(
                "metering report rejected: HTTP %s",
                resp.status_code,
                extra={"event": "metering_report_rejected"},
            )
    except Exception as e:  # noqa: BLE001 - 上报失败不影响主流程（含网络/loop 异常）
        logger.error(
            "metering report failed: %s", e,
            extra={"event": "metering_report_fail"},
        )
