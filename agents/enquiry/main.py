"""Container entrypoint for Enquiry Agent."""

from __future__ import annotations

import os

import redis

from agents.enquiry.agent import EnquiryAgent
from agents.runner import create_agent_service
from ts_agent_core.audit import AuditLogger
from ts_agent_core.budgets import BudgetAndControlGuard
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient

cfg = get_settings()
r_client = redis.Redis.from_url(os.getenv("REDIS_URL", cfg.redis_url))
agent = EnquiryAgent(
    settings=cfg,
    llm_client=LLMClient.from_config(
        agent_id="enquiry", provider_name=cfg.llm_provider, model=cfg.llm_model
    ),
    audit_logger=AuditLogger(os.getenv("DATABASE_URL", cfg.database_url)),
    guard=BudgetAndControlGuard(r_client, "enquiry", cfg.get_budget("enquiry")),
)
app = create_agent_service(agent)
