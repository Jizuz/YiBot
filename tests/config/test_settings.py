"""T4：配置集中管理测试（spec: production-hardening / design: 方案选型#10）。

红阶段断言口径：
- 默认值正确（鉴权/配额开关、TTL、配额额度、模型参数）；
- 环境变量覆盖生效（旧变量名天然兼容：字段名与现有 env 同名）；
- get_settings() 单例；
- env_file 可禁用（保证测试不受本地 .env 干扰）。
"""

from config.settings import Settings, get_settings


def _fresh(monkeypatch, **env_items):
    """构造一个不读 .env、只受 os.environ 影响的 Settings。"""
    for key in (
        "USER_CENTER_JWKS_URL", "USER_CENTER_JWT_PUBLIC_KEY",
        "AMAP_KEY", "GLM_MODEL_ID",
        "LLM_DAILY_TOKEN_QUOTA", "REDIS_HOST",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env_items.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)


def test_defaults(monkeypatch):
    settings = _fresh(monkeypatch)
    assert settings.AUTH_ENABLED is True
    assert settings.QUOTA_ENFORCE is True
    assert settings.LLM_DAILY_TOKEN_QUOTA == 50000
    assert settings.QUOTA_WARN_RATIO == 0.8
    assert settings.LLM_TEMPERATURE == 0.7
    assert settings.LLM_TIMEOUT_SECONDS > 0
    assert settings.LLM_MAX_RETRIES >= 0
    # 签发密钥随身份域剥离——配置里不得再有 JWT_SECRET / JWT_REFRESH_SECRET
    assert not hasattr(settings, "JWT_SECRET")
    assert not hasattr(settings, "JWT_REFRESH_SECRET")
    # 验签公钥来源：静态 PEM 或用户中心 JWKS
    assert settings.USER_CENTER_JWT_PUBLIC_KEY == ""
    assert settings.USER_CENTER_JWKS_URL == ""


def test_env_override(monkeypatch):
    settings = _fresh(
        monkeypatch,
        USER_CENTER_JWKS_URL="http://127.0.0.1:18090/.well-known/jwks.json",
        USER_CENTER_JWT_PUBLIC_KEY="-----BEGIN PUBLIC KEY-----\nFAKE\n-----END PUBLIC KEY-----",
        AMAP_KEY="amap-new",
        GLM_MODEL_ID="glm-4",
        LLM_DAILY_TOKEN_QUOTA="100",
        REDIS_HOST="10.0.0.2",
    )
    assert settings.USER_CENTER_JWKS_URL == "http://127.0.0.1:18090/.well-known/jwks.json"
    assert "BEGIN PUBLIC KEY" in settings.USER_CENTER_JWT_PUBLIC_KEY
    assert settings.AMAP_KEY == "amap-new"
    assert settings.GLM_MODEL_ID == "glm-4"
    assert settings.LLM_DAILY_TOKEN_QUOTA == 100
    assert settings.REDIS_HOST == "10.0.0.2"


def test_bool_override(monkeypatch):
    settings = _fresh(monkeypatch, AUTH_ENABLED="false", QUOTA_ENFORCE="false")
    assert settings.AUTH_ENABLED is False
    assert settings.QUOTA_ENFORCE is False


def test_get_settings_is_singleton():
    first = get_settings()
    second = get_settings()
    assert first is second
    get_settings.cache_clear()
