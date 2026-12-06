"""Tests for configurable LLM providers (OpenRouter, Anthropic, OpenAI, Agnes-AI, DeepSeek)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from services.dashboard.app import create_app
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.llm import (
    SUPPORTED_LLM_PROVIDERS,
    AnthropicProvider,
    LLMClient,
    OpenAICompatibleProvider,
)


@pytest.mark.parametrize(
    ("provider_name", "expected_url"),
    [
        ("openrouter", "https://openrouter.ai/api/v1"),
        ("openai", "https://api.openai.com/v1"),
        ("deepseek", "https://api.deepseek.com/v1"),
        ("agnes-ai", "https://api.agnes-ai.com/v1"),
    ],
)
def test_openai_compatible_provider_defaults(
    monkeypatch: pytest.MonkeyPatch, provider_name: str, expected_url: str
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert provider_name in SUPPORTED_LLM_PROVIDERS
    client = LLMClient.from_config(
        agent_id="enquiry",
        provider_name=provider_name,
        model="test-model",
        api_key="sk-test-1234",
    )
    assert isinstance(client.provider, OpenAICompatibleProvider)
    assert client.provider.provider_name == provider_name
    assert client.provider.base_url == expected_url


def test_anthropic_and_custom_local_provider() -> None:
    ant = LLMClient.from_config(
        agent_id="enquiry",
        provider_name="anthropic",
        model="claude-sonnet-4-6",
        api_key="sk-ant-test",
    )
    assert isinstance(ant.provider, AnthropicProvider)

    local = LLMClient.from_config(
        agent_id="enquiry",
        provider_name="custom",
        model="llama3.1:8b",
        base_url="http://host.docker.internal:11434/v1",
    )
    assert isinstance(local.provider, OpenAICompatibleProvider)
    assert local.provider.provider_name == "custom"
    assert local.provider.allow_empty_key is True
    assert local.provider.base_url == "http://host.docker.internal:11434/v1"


def test_admin_console_accepts_new_providers_and_local_custom_url(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "settings.yaml").write_text("practice:\n  timezone: Asia/Singapore\n")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    app = create_app(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        config_dir=cfg_dir,
        skills_dir=skills_dir,
        admin_enabled=True,
    )
    client = TestClient(app)
    hdrs = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}

    # OpenRouter + DeepSeek
    r1 = client.post(
        "/api/admin/llm-config",
        headers=hdrs,
        json={
            "llm_provider": "openrouter",
            "llm_model": "anthropic/claude-sonnet-4-6",
            "llm_base_url": "https://openrouter.ai/api/v1",
            "governance_llm_provider": "deepseek",
            "governance_llm_model": "deepseek-reasoner",
            "governance_llm_base_url": "https://api.deepseek.com/v1",
        },
    )
    assert r1.status_code == 200

    # Custom local model (http://host.docker.internal:11434/v1) + Agnes-AI
    r2 = client.post(
        "/api/admin/llm-config",
        headers=hdrs,
        json={
            "llm_provider": "custom",
            "llm_model": "qwen2.5:14b",
            "llm_base_url": "http://host.docker.internal:11434/v1",
            "governance_llm_provider": "agnes-ai",
            "governance_llm_model": "agnes-pro",
            "governance_llm_base_url": "https://api.agnes-ai.com/v1",
        },
    )
    assert r2.status_code == 200

    # Unknown provider rejected
    r_bad_prov = client.post(
        "/api/admin/llm-config",
        headers=hdrs,
        json={
            "llm_provider": "unknown-vendor",
            "llm_model": "x",
            "governance_llm_provider": "openai",
            "governance_llm_model": "gpt-4o",
        },
    )
    assert r_bad_prov.status_code == 400

    # Custom provider still blocks arbitrary external attacker host
    r_bad_host = client.post(
        "/api/admin/llm-config",
        headers=hdrs,
        json={
            "llm_provider": "custom",
            "llm_model": "x",
            "llm_base_url": "https://attacker.evil/v1",
            "governance_llm_provider": "openai",
            "governance_llm_model": "gpt-4o",
        },
    )
    assert r_bad_host.status_code == 400
