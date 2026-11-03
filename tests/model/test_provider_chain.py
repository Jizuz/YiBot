"""T2：候选链配置与多候选构造测试（spec: llm-failover / design: 选型#4）。

覆盖：LLM_PROVIDERS JSON 解析 / 默认值 / 未配置回退 GLM_* 单候选（现状） /
build_candidate_model 各候选独立参数 + 挂 TokenMeter（计量跟随红线）。
"""

import json

import pytest
from langchain_openai import ChatOpenAI

from config import settings as settings_mod
from config.settings import get_settings
from model import provider as provider_mod
from model.callbacks.token_meter import TokenMeterCallbackHandler
from model.failover import ProviderConfig, parse_providers


@pytest.fixture(autouse=True)
def _reset_settings(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDERS", raising=False)
    monkeypatch.delenv("LLM_FAILOVER_ENABLED", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_defaults():
    s = get_settings()
    assert s.LLM_FAILOVER_ENABLED is True
    assert s.LLM_CIRCUIT_FAIL_THRESHOLD == 3
    assert s.LLM_CIRCUIT_COOLDOWN == 300


def test_parse_providers_from_json(monkeypatch):
    chain = [
        {"name": "dashscope", "base_url": "https://a", "api_key": "k1",
         "model": "qwen3.8-flash", "timeout": 60.0},
        {"name": "glm", "base_url": "https://b", "api_key": "k2",
         "model": "glm-4-flash", "timeout": 45.0},
    ]
    monkeypatch.setenv("LLM_PROVIDERS", json.dumps(chain))
    get_settings.cache_clear()
    result = parse_providers(get_settings())
    assert [c.name for c in result] == ["dashscope", "glm"]  # 有序候选链
    assert result[1].model == "glm-4-flash" and result[1].timeout == 45.0


def test_parse_providers_fallback_to_legacy_single(monkeypatch):
    """未配置候选链 → 回退现状单候选（GLM_* 直读，零配置迁移）。"""
    monkeypatch.setenv("GLM_BASE_URL", "https://legacy")
    monkeypatch.setenv("GLM_MODEL_ID", "legacy-model")
    monkeypatch.setenv("GLM_API_KEY", "legacy-key")
    get_settings.cache_clear()
    result = parse_providers(get_settings())
    assert len(result) == 1
    assert result[0].base_url == "https://legacy"
    assert result[0].model == "legacy-model"


def test_parse_providers_invalid_json_falls_back(monkeypatch, caplog):
    monkeypatch.setenv("LLM_PROVIDERS", "{不是合法JSON")
    get_settings.cache_clear()
    result = parse_providers(get_settings())
    assert len(result) == 1  # 坏配置不致命：回退单候选


def test_build_candidate_model_carries_config():
    cfg = ProviderConfig(
        name="glm", base_url="https://b", api_key="k2",
        model="glm-4-flash", timeout=45.0,
    )
    model = provider_mod.build_candidate_model(cfg)
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "glm-4-flash"
    assert str(model.openai_api_base) == "https://b"
    assert model.openai_api_key is not None and "k2" in model.openai_api_key.get_secret_value()


def test_build_candidate_model_attaches_token_meter():
    """CR 红线：每个候选实例构造时必须挂 TokenMeter（计量随切换跟随）。"""
    cfg = ProviderConfig(
        name="x", base_url="https://x", api_key="k", model="m", timeout=30.0,
    )
    model = provider_mod.build_candidate_model(cfg)
    meters = [cb for cb in (model.callbacks or [])
              if isinstance(cb, TokenMeterCallbackHandler)]
    assert meters, "候选实例必须默认挂 TokenMeter"


def test_build_candidate_model_override_callbacks():
    cfg = ProviderConfig(
        name="x", base_url="https://x", api_key="k", model="m", timeout=30.0,
    )
    marker = TokenMeterCallbackHandler()
    model = provider_mod.build_candidate_model(cfg, callbacks=[marker])
    assert marker in (model.callbacks or [])
