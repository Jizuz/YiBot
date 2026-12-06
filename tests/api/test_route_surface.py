"""路由面：身份域端点下线后的对外契约（task 9.1 / 9.3）。

剥离后的路由面断言：

- `/user/login`、`/user/token/refresh`、`/user/logout` **不存在**——身份域已整体迁至用户中心；
- `/user/add`、`/user/detail/mobile`、`/user/delete/{mobile}` **不存在**——旧伪登录接口下线；
- `/user/quota` **保留**：前缀仍为 `/user`，响应 `data{date,used,quota,remaining}` 与入参不变
  （响应结构由 tests/api/test_quota_enforce.py 覆盖）。
"""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def app_paths():
    """应用的 OpenAPI 路径集合（不启动 lifespan——避免外部依赖）。"""
    from main import app

    return set(app.openapi()["paths"].keys())


def test_auth_endpoints_removed(app_paths):
    """鉴权三端点下线（登录 / 续期 / 登出全部由用户中心承接）。"""
    for gone in ("/user/login", "/user/token/refresh", "/user/logout"):
        assert gone not in app_paths, f"{gone} 应当下线"


def test_legacy_pseudo_login_endpoints_removed(app_paths):
    """旧伪登录接口下线（/user/add、/user/detail/mobile、/user/delete/{mobile}）。"""
    for gone in ("/user/add", "/user/detail/mobile", "/user/delete/{mobile}"):
        assert gone not in app_paths, f"{gone} 应当下线"


def test_quota_route_kept(app_paths):
    """配额查询保留（业务面零改动）。"""
    assert "/user/quota" in app_paths


def test_removed_endpoints_return_404():
    """已下线的端点确实 404（路由面与文档一致）。"""
    from main import app

    client = TestClient(app)  # 不进 lifespan：避免外部依赖
    assert client.post("/user/login", json={"mobile": "1", "password": "x"}).status_code == 404
    assert client.post("/user/token/refresh", json={"refresh_token": "x"}).status_code == 404
    assert client.post("/user/logout", json={}).status_code == 404
    assert client.post("/user/add", json={}).status_code == 404
    assert client.get("/user/detail/mobile", params={"mobile": "1"}).status_code == 404
    assert client.post("/user/delete/13800000000").status_code == 404
