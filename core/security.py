"""令牌复核：RS256 公钥验签 + jti 黑名单（用户中心签发，YiBot 只验不签）。

剥离后的职责边界（design D2 / D4 / D21）：

- **签发归用户中心**——YiBot 不再持有任何签发密钥，私钥面收敛到用户中心；
- **YiBot 只做复核**——RS256 公钥验签 + jti 黑名单吊销复核（网关无状态验签无吊销，
  即时性由本层守住）；
- **claims 消费契约零变化**——sub / uid / mobile / role / scopes / type / jti 一字不改，
  只是签名算法与密钥形态从 HS256/K 换成 RS256/JWKS；
- **吊销黑名单键名 `auth:deny:{jti}` 零改动**（与用户中心 Redis 键空间一致）。

验签公钥来源二选一：

- `USER_CENTER_JWT_PUBLIC_KEY`——静态 PEM 公钥（离线部署 / 测试）；
- `USER_CENTER_JWKS_URL`——用户中心 JWKS 端点，按 kid 匹配并缓存（轮换期双 kid 并存）。
"""

import json
import logging
import threading
import time

import jwt as pyjwt

from core.biz_codes import BIZ_CODE
from config.settings import get_settings

logger = logging.getLogger("yibot.core.security")

TOKEN_TYPE_ACCESS = "access"

# 验签算法白名单——只认 RS256（防算法混淆：用公钥当 HMAC 密钥）
ALLOWED_ALGORITHMS = ["RS256"]

# JWKS 缓存有效期（秒）——轮换期以「kid 未命中」触发强制刷新兜底
JWKS_CACHE_TTL_SECONDS = 300

_jwks_cache: dict = {"keys": {}, "fetched_at": 0.0}
_jwks_lock = threading.Lock()


class SecurityError(Exception):
    """令牌校验失败（code 对应统一业务码段）。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def deny_key(jti: str) -> str:
    """吊销黑名单键——**键名零改动**（与用户中心 Redis 键空间一致）。"""
    return f"auth:deny:{jti}"


def reset_jwks_cache() -> None:
    """清空 JWKS 缓存（轮换强制刷新 / 测试隔离用）。"""
    with _jwks_lock:
        _jwks_cache["keys"] = {}
        _jwks_cache["fetched_at"] = 0.0


def fetch_jwks(url: str) -> dict:
    """拉取 JWKS 公钥集文档。"""
    import httpx

    response = httpx.get(url, timeout=5.0)
    response.raise_for_status()
    return response.json()


def _parse_jwks(document: dict) -> dict:
    """JWKS 文档 → {kid: 公钥对象}（跳过不可用的条目，不影响其余 kid）。"""
    keys: dict = {}
    for jwk in (document or {}).get("keys", []):
        kid = jwk.get("kid")
        if not kid:
            continue
        try:
            keys[kid] = pyjwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "jwks key unusable: kid=%s err=%s",
                kid, exc, extra={"event": "jwks_key_invalid"},
            )
    return keys


def _jwks_keys(force_refresh: bool = False) -> dict:
    """取公钥集（带 TTL 缓存）。

    拉取失败时**沿用既有缓存**——密钥轮换窗口内的网络抖动不应打断复核。
    """
    settings = get_settings()
    url = settings.USER_CENTER_JWKS_URL
    if not url:
        return {}
    now = time.time()
    with _jwks_lock:
        if (
            not force_refresh
            and _jwks_cache["keys"]
            and now - _jwks_cache["fetched_at"] < JWKS_CACHE_TTL_SECONDS
        ):
            return _jwks_cache["keys"]
        try:
            document = fetch_jwks(url)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "jwks fetch failed: %s", exc, extra={"event": "jwks_fetch_failed"}
            )
            return _jwks_cache["keys"]
        keys = _parse_jwks(document)
        if keys:
            _jwks_cache["keys"] = keys
            _jwks_cache["fetched_at"] = now
        return keys


def _load_static_public_key(pem: str):
    """加载静态 PEM 公钥。"""
    from cryptography.hazmat.primitives import serialization

    text = pem.replace("\\n", "\n").strip()
    try:
        return serialization.load_pem_public_key(text.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        # 配置错误（不是令牌错误）——显式抛出，避免被误判成 40103
        raise RuntimeError(
            "USER_CENTER_JWT_PUBLIC_KEY 不是合法的 PEM 公钥，请检查配置"
        ) from exc


def _public_key_for(token: str):
    """按令牌头解析验签公钥。

    静态 PEM 优先；否则走 JWKS 按 kid 匹配——kid 未命中即强制刷新一次
    （密钥轮换期新 kid 上线，旧 kid 在有效期内并存）。
    """
    settings = get_settings()
    try:
        header = pyjwt.get_unverified_header(token)
    except pyjwt.InvalidTokenError as exc:
        raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌无效") from exc

    if header.get("alg") not in ALLOWED_ALGORITHMS:
        # 显式算法白名单——HS256 等一律拒绝（算法混淆防护）
        raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌算法不受支持")

    if settings.USER_CENTER_JWT_PUBLIC_KEY:
        return _load_static_public_key(settings.USER_CENTER_JWT_PUBLIC_KEY)

    kid = header.get("kid")
    keys = _jwks_keys()
    if kid and kid not in keys:
        keys = _jwks_keys(force_refresh=True)
    if kid:
        key = keys.get(kid)
        if key is None:
            raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌公钥未知")
        return key
    if len(keys) == 1:
        return next(iter(keys.values()))
    raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌公钥未知")


def _decode_access(token: str) -> dict:
    """RS256 验签 + 过期/类型校验。"""
    key = _public_key_for(token)
    try:
        payload = pyjwt.decode(
            token, key, algorithms=ALLOWED_ALGORITHMS  # 显式算法白名单
        )
    except pyjwt.ExpiredSignatureError as exc:
        raise SecurityError(BIZ_CODE.TOKEN_EXPIRED, "令牌已过期") from exc
    except pyjwt.InvalidTokenError as exc:
        raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌无效") from exc
    if payload.get("type") != TOKEN_TYPE_ACCESS or not payload.get("jti"):
        raise SecurityError(BIZ_CODE.TOKEN_INVALID, "令牌类型无效")
    return payload


async def verify_access(token: str, redis) -> dict:
    """复核 access：RS256 验签 → exp → type → jti 黑名单。

    黑名单键 `auth:deny:{jti}` 与用户中心一致——吊销即时性由本层守住。
    """
    payload = _decode_access(token)
    if await redis.get(deny_key(payload["jti"])):
        raise SecurityError(BIZ_CODE.TOKEN_REVOKED, "令牌已吊销")
    return payload
