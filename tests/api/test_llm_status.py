"""T7：LLM 状态管理端点测试（spec: llm-failover）。

覆盖：鉴权（401）/ 统一响应结构 / snapshot 无密钥 / enabled 与 current。
"""

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import BigInteger, Integer, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.deps.auth import get_current_user
from api.deps.db import get_db
from api.responses import TraceIdMiddleware, register_exception_handlers
from api.routes import llm_status as llm_status_routes
from core import security
from data.mysql.conn import Base
from data.mysql.models.user import User
from data.redis_client import close_redis, init_redis
from model.failover import ProviderConfig, ProviderRegistry, reset_registry


@pytest.fixture
def client_fixture(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "s1")
    monkeypatch.setenv("JWT_REFRESH_SECRET", "s2")
    security.get_settings.cache_clear()

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    User.__table__.c.id.type = BigInteger().with_variant(Integer(), "sqlite")
    Base.metadata.create_all(engine, tables=[User.__table__])
    session_factory = sessionmaker(bind=engine)
    redis = init_redis(fake=True)

    # 注入测试 registry（双候选，无密钥泄漏面）
    registry = ProviderRegistry(
        chain=[
            ProviderConfig(name="dashscope", base_url="https://a",
                           api_key="secret-a", model="qwen3.8-flash", timeout=60),
            ProviderConfig(name="glm", base_url="https://b",
                           api_key="secret-b", model="glm-4-flash", timeout=45),
        ],
        redis=redis, threshold=3, cooldown=300, enabled=True,
    )
    reset_registry()
    import model.failover as fo

    original = fo.get_registry

    def _fake_get():
        return registry

    monkeypatch.setattr(fo, "get_registry", _fake_get)
    monkeypatch.setattr(llm_status_routes, "get_registry", _fake_get)

    app = FastAPI()
    app.add_middleware(TraceIdMiddleware)
    register_exception_handlers(app)
    app.state.redis = redis
    app.include_router(llm_status_routes.router)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    close_redis()
    monkeypatch.setattr(fo, "get_registry", original)
    security.get_settings.cache_clear()
    engine.dispose()


def _auth_headers():
    token = security.issue_access_only(1, "13800000001", "user")
    return {"Authorization": f"Bearer {token}"}


def test_requires_auth(client_fixture):
    resp = client_fixture.get("/user/llm-status")
    assert resp.status_code == 401


def test_status_shape_and_no_secrets(client_fixture):
    resp = client_fixture.get("/user/llm-status", headers=_auth_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0 and body["trace_id"]
    data = body["data"]
    assert data["enabled"] is True
    assert data["current"] == "dashscope"
    assert len(data["providers"]) == 2
    payload = str(data)
    assert "secret-a" not in payload and "secret-b" not in payload
    assert "api_key" not in payload
    assert data["providers"][0]["model"] == "qwen3.8-flash"
