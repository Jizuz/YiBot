"""unify-gateway（任务18红）：Token 计量可选上报（spec: gateway-identity 计量终态）。

本地入账成功后同步 HTTP 上报控制面（/internal/metering/report），
失败不阻断主流程（与本地计量语义一致）；开关可关。
"""

import asyncio
import json
from datetime import date

import httpx
import pytest

from core import metering_report
from data.redis_client import close_redis, init_redis


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("METERING_REPORT_ENABLED", "true")
    monkeypatch.setenv(
        "DUBHEHUB_CONTROL_PLANE_BASE", "http://cp.test:18081")
    monkeypatch.setenv("DUBHEHUB_INTERNAL_TOKEN", "internal-tok")
    yield
    close_redis()


def make_client(handler):
    """注入 MockTransport 工厂（每请求独立 client 语义下替换工厂）。"""
    metering_report._client_factory = lambda base_url, timeout: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=base_url)


# ---------------- 上报语义 ----------------

def test_report_usage_posts_expected_body():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["token"] = request.headers.get("X-Internal-Token")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    make_client(handler)
    asyncio.run(metering_report.report_usage(42, 123))

    assert captured["path"] == "/internal/metering/report"
    assert captured["token"] == "internal-tok"
    assert captured["body"]["uid"] == "42"
    assert captured["body"]["tokens"] == 123
    assert captured["body"]["source"] == "yibot"
    assert captured["body"]["date"] == date.today().isoformat()


def test_report_failure_does_not_raise():
    make_client(lambda r: httpx.Response(500))
    asyncio.run(metering_report.report_usage(42, 10))  # 不抛即通过

    def net_fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    make_client(net_fail)
    asyncio.run(metering_report.report_usage(42, 10))  # 网络失败同样不抛


def test_report_disabled_skips_http():
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, json={"ok": True})

    make_client(handler)
    metering_report.set_enabled(False)
    try:
        asyncio.run(metering_report.report_usage(42, 10))
    finally:
        metering_report.set_enabled(True)
    assert called["n"] == 0, "开关关闭不应发起上报"


def test_zero_tokens_skips_http():
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, json={"ok": True})

    make_client(handler)
    asyncio.run(metering_report.report_usage(42, 0))
    assert called["n"] == 0, "零用量不值得上报"


# ---------------- token_meter 入账挂点 ----------------

def test_meter_worker_reports_after_local_record(monkeypatch):
    """本地入账成功后触发上报（同批合并一次）。"""
    reported = []

    async def spy_report(uid, tokens):
        reported.append((uid, tokens))

    monkeypatch.setattr(metering_report, "report_usage", spy_report)

    from model.callbacks import token_meter as tm
    from core import quota

    redis = init_redis(fake=True)
    handler = tm.TokenMeterCallbackHandler(redis=redis)
    handler.pending_queue().put((42, 100))
    handler.pending_queue().put((42, 50))

    count = asyncio.run(handler.drain_once())

    assert count == 2
    assert reported == [(42, 150)], "上报应为本地同批合并值"
