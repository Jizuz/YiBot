"""测试支撑：本地签发「用户中心风格」的 RS256 令牌。

剥离后 YiBot 不持签发密钥，但单测仍需合法令牌驱动复核链路——本模块用
**测试专用** RSA 密钥签发，并把对应公钥注入验签配置（见 conftest.py）。
"""

import time
import uuid

import jwt as pyjwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_KEY_PAIR = None


def key_pair():
    """测试用 RSA 密钥对（进程内固定）。"""
    global _KEY_PAIR
    if _KEY_PAIR is None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("utf-8")
        _KEY_PAIR = (key, pem)
    return _KEY_PAIR


def public_key_pem() -> str:
    """测试公钥 PEM（注入 USER_CENTER_JWT_PUBLIC_KEY）。"""
    return key_pair()[1]


def default_scopes(uid) -> list:
    """普通用户的 scope 集合（与用户中心 RBAC 基线一致）。"""
    return [
        "weather:*:read",
        f"rights:{uid}:read",
        f"rights:{uid}:write",
        "store:*:read",
        "kb:*:read",
    ]


def mint_access_token(uid=42, mobile="13800000001", role="user", scopes=None, **overrides) -> str:
    """签发一枚 access 令牌（claims 口径与用户中心一致）。"""
    key, _ = key_pair()
    now = int(time.time())
    payload = {
        "sub": str(uid),
        "uid": str(uid),
        "mobile": mobile,
        "role": role,
        "scopes": default_scopes(uid) if scopes is None else scopes,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + 1800,
    }
    payload.update(overrides)
    return pyjwt.encode(
        payload, key, algorithm="RS256", headers={"kid": "test-kid"}
    )
