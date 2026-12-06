"""Container entrypoint for independent Governance and Audit Agent."""

from __future__ import annotations

import os

import redis

from agents.governance.agent import GovernanceAgent
from agents.runner import create_agent_service
from ts_agent_core.audit import AuditLogger
from ts_agent_core.budgets import BudgetAndControlGuard
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient

cfg = get_settings()
r_client = redis.Redis.from_url(os.getenv("REDIS_URL", cfg.redis_url))
agent = GovernanceAgent(
    redis_client=r_client,
    settings=cfg,
    llm_client=LLMClient.from_config(
        agent_id="governance",
        provider_name=cfg.governance_llm_provider,
        model=cfg.governance_llm_model,
        api_key=os.getenv("GOVERNANCE_API_KEY"),
    ),
    audit_logger=AuditLogger(os.getenv("DATABASE_URL", cfg.database_url)),
    guard=BudgetAndControlGuard(r_client, "governance", cfg.get_budget("governance")),
)
app = create_agent_service(agent)
