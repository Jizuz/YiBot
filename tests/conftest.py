"""测试夹具：注入用户中心公钥 + 提供测试令牌签发。

剥离后 **YiBot 不再持有任何签发密钥**（签发归用户中心），但复核链路的单测
仍需要一枚合法令牌来驱动。`tests/support.py` 用一对**测试专用** RSA 密钥在本地
签发，并把对应**公钥**注入验签配置——复核链路走真验签（不打桩），生产代码路径零改动。

claims 与用户中心签发口径一致（design D2）：
sub(=uid 字符串) / uid / mobile / role / scopes / type=access / jti / iat / exp。
"""

import sys
from pathlib import Path

import pytest

# 让 tests/ 下的模块可互相 import（tests/support.py）
sys.path.insert(0, str(Path(__file__).parent))

from support import mint_access_token, public_key_pem  # noqa: E402


@pytest.fixture(autouse=True)
def _user_center_public_key(monkeypatch):
    """把测试公钥注入验签配置。"""
    from config.settings import get_settings

    from core import security

    monkeypatch.setenv("USER_CENTER_JWT_PUBLIC_KEY", public_key_pem())
    monkeypatch.setenv("USER_CENTER_JWKS_URL", "")
    get_settings.cache_clear()
    security.reset_jwks_cache()
    yield
    get_settings.cache_clear()
    security.reset_jwks_cache()


@pytest.fixture
def mint_token():
    """签发一枚「用户中心风格」的 access 令牌（测试专用）。"""
    return mint_access_token
