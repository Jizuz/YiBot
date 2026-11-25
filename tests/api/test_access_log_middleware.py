"""unify-gateway：API 入口访问日志中间件测试。"""

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.middleware_access_log import ApiAccessLogMiddleware
from api.responses import TraceIdMiddleware


@pytest.fixture
def client():
    # 安装 trace_id Record 工厂（生产由 main.py setup_logging 完成；此处仅工厂不强加 handler）
    from core import logging as core_logging

    core_logging.setup_logging(json_stream=False)

    app = FastAPI()

    @app.get("/probe")
    def probe():
        return {"ok": True}

    @app.post("/probe-post")
    def probe_post():
        return {"ok": True}

    # 挂载顺序与 main.py 一致：AccessLog 在 TraceId 内层（trace_id 已生成）
    app.add_middleware(ApiAccessLogMiddleware)
    app.add_middleware(TraceIdMiddleware)

    access_logger = logging.getLogger("yibot.api.access")
    access_logger.setLevel(logging.INFO)
    access_logger.propagate = True  # 防 test_logging 先跑关闭传播
    with TestClient(app) as c:
        yield c


def _access_records(caplog):
    return [r for r in caplog.records if r.name == "yibot.api.access"]


def test_get_request_logged_once_with_method_and_path(client, caplog):
    with caplog.at_level(logging.INFO, logger="yibot.api.access"):
        resp = client.get("/probe", params={"q": "1"})
    assert resp.status_code == 200
    records = _access_records(caplog)
    assert len(records) == 1, "入口应恰好打一行"
    msg = records[0].getMessage()
    assert "GET /probe?q=1" in msg
    assert records[0].event == "api_access"


def test_post_request_logged_with_method(client, caplog):
    with caplog.at_level(logging.INFO, logger="yibot.api.access"):
        client.post("/probe-post")
    records = _access_records(caplog)
    assert any("POST /probe-post" in r.getMessage() for r in records)


def test_gateway_identity_hint_logged(client, caplog):
    with caplog.at_level(logging.INFO, logger="yibot.api.access"):
        client.get("/probe", headers={"X-User-Id": "42"})
    records = _access_records(caplog)
    assert records and "uid=42" in records[0].getMessage()


def test_trace_id_present_on_access_record(client, caplog):
    with caplog.at_level(logging.INFO, logger="yibot.api.access"):
        client.get("/probe", headers={"X-Request-Id": "req-log-1"})
    records = _access_records(caplog)
    assert records, "应有入口日志"
    trace_id = getattr(records[0], "trace_id", None)
    assert trace_id == "req-log-1", "入口日志应携带 trace_id"
