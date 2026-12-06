"""Configuration loader for TS-Office."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


def _default_config_dir() -> Path:
    env_dir = os.getenv("TS_CONFIG_DIR")
    if env_dir:
        return Path(env_dir)
    return Path.cwd() / "config"


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


class BudgetLimit(BaseModel):
    """Per-agent daily and monthly spend and rate limits."""

    daily_sgd_cap: float = 5.0
    monthly_sgd_cap: float = 100.0
    daily_token_cap: int = 250_000
    max_requests_per_minute: int = 20


class Settings(BaseModel):
    """Global runtime settings loaded from YAML and environment variables."""

    timezone: str = "Asia/Singapore"
    default_currency: str = "SGD"
    overseas_currency: str = "USD"
    gst_rate: float = 0.09
    document_page_size: str = "A4"
    llm_provider: str = Field(default_factory=lambda: os.getenv("LLM_PROVIDER", "anthropic"))
    llm_model: str = Field(default_factory=lambda: os.getenv("LLM_MODEL", "claude-sonnet-4-6"))
    llm_base_url: str = Field(default_factory=lambda: os.getenv("LLM_BASE_URL", ""))
    governance_llm_provider: str = Field(
        default_factory=lambda: os.getenv("GOVERNANCE_LLM_PROVIDER", "openai")
    )
    governance_llm_model: str = Field(
        default_factory=lambda: os.getenv("GOVERNANCE_LLM_MODEL", "gpt-4o")
    )
    governance_llm_base_url: str = Field(
        default_factory=lambda: os.getenv("GOVERNANCE_LLM_BASE_URL", "")
    )
    database_url: str = Field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            "postgresql://ts_office:change_me_postgres_password@localhost:5432/ts_office",
        )
    )
    redis_url: str = Field(default_factory=lambda: os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    mcp_gateway_url: str = Field(
        default_factory=lambda: os.getenv("MCP_GATEWAY_URL", "http://mcp-gateway:8001")
    )
    approval_gateway_url: str = Field(
        default_factory=lambda: os.getenv("APPROVAL_GATEWAY_URL", "http://approval-gateway:8002")
    )
    autonomy: dict[str, dict[str, str]] = Field(default_factory=dict)
    default_autonomy: str = "L0"
    budgets: dict[str, BudgetLimit] = Field(default_factory=dict)
    default_budget: BudgetLimit = Field(default_factory=BudgetLimit)
    mcp_tools: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mcp_agent_scopes: dict[str, list[str]] = Field(default_factory=dict)
    retention_days: dict[str, int] = Field(default_factory=dict)

    def get_autonomy_level(self, agent_id: str, action_type: str) -> str:
        """Return configured autonomy level (L0-L3) for an agent action."""
        return self.autonomy.get(agent_id, {}).get(action_type, self.default_autonomy)

    def get_budget(self, agent_id: str) -> BudgetLimit:
        """Return budget limits for an agent, falling back to defaults."""
        return self.budgets.get(agent_id, self.default_budget)

    def is_tool_allowed(self, agent_id: str, tool_name: str) -> bool:
        """Check whether an agent is permitted to call a given MCP tool."""
        return tool_name in self.mcp_agent_scopes.get(agent_id, [])

    def tool_requires_approval(self, tool_name: str) -> bool:
        """Check whether a tool requires a valid approval token before execution."""
        tool_cfg = self.mcp_tools.get(tool_name, {})
        return bool(tool_cfg.get("requires_approval", True))


@lru_cache(maxsize=1)
def get_settings(config_dir: Path | None = None) -> Settings:
    """Load and cache TS-Office settings from YAML config files."""
    cfg_dir = config_dir or _default_config_dir()
    settings_yaml = _load_yaml(cfg_dir / "settings.yaml")
    autonomy_yaml = _load_yaml(cfg_dir / "autonomy.yaml")
    budgets_yaml = _load_yaml(cfg_dir / "budgets.yaml")
    scopes_yaml = _load_yaml(cfg_dir / "mcp_scopes.yaml")
    retention_yaml = _load_yaml(cfg_dir / "retention.yaml")

    practice = settings_yaml.get("practice", {})
    financial = settings_yaml.get("financial", {})
    llm_cfg = settings_yaml.get("llm", {})

    default_budget = BudgetLimit(**budgets_yaml.get("defaults", {}))
    agent_budgets: dict[str, BudgetLimit] = {}
    for agent_name, raw_budget in budgets_yaml.get("agents", {}).items():
        merged = {**default_budget.model_dump(), **(raw_budget or {})}
        agent_budgets[agent_name] = BudgetLimit(**merged)

    return Settings(
        timezone=practice.get("timezone", "Asia/Singapore"),
        default_currency=financial.get("default_currency", "SGD"),
        overseas_currency=financial.get("overseas_currency", "USD"),
        gst_rate=float(financial.get("gst_rate", 0.09)),
        document_page_size=financial.get("document_page_size", "A4"),
        llm_provider=os.getenv("LLM_PROVIDER", llm_cfg.get("default_provider", "anthropic")),
        llm_model=os.getenv("LLM_MODEL", llm_cfg.get("default_model", "claude-sonnet-4-6")),
        llm_base_url=os.getenv("LLM_BASE_URL", llm_cfg.get("default_base_url", "")),
        governance_llm_provider=os.getenv(
            "GOVERNANCE_LLM_PROVIDER", llm_cfg.get("governance_provider", "openai")
        ),
        governance_llm_model=os.getenv(
            "GOVERNANCE_LLM_MODEL", llm_cfg.get("governance_model", "gpt-4o")
        ),
        governance_llm_base_url=os.getenv(
            "GOVERNANCE_LLM_BASE_URL", llm_cfg.get("governance_base_url", "")
        ),
        autonomy=autonomy_yaml.get("agents", {}),
        default_autonomy=autonomy_yaml.get("default_level", "L0"),
        budgets=agent_budgets,
        default_budget=default_budget,
        mcp_tools=scopes_yaml.get("tools", {}),
        mcp_agent_scopes=scopes_yaml.get("agent_scopes", {}),
        retention_days=retention_yaml.get("retention_days", {}),
    )
