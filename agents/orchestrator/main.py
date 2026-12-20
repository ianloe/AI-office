"""Container entrypoint for Orchestrator Agent."""

from __future__ import annotations

import os

import redis

from agents.orchestrator.agent import OrchestratorAgent
from agents.orchestrator.scheduler import PostgresJobRunStore, scheduler_loop
from agents.runner import create_agent_service
from ts_agent_core.audit import AuditLogger
from ts_agent_core.budgets import BudgetAndControlGuard
from ts_agent_core.bus import MessageBus
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient

cfg = get_settings()
r_client = redis.Redis.from_url(os.getenv("REDIS_URL", cfg.redis_url))
db_url = os.getenv("DATABASE_URL", cfg.database_url)
bus = MessageBus(r_client)
agent = OrchestratorAgent(
    bus=bus,
    settings=cfg,
    llm_client=LLMClient.from_config(
        agent_id="orchestrator", provider_name=cfg.llm_provider, model=cfg.llm_model
    ),
    audit_logger=AuditLogger(db_url),
    guard=BudgetAndControlGuard(r_client, "orchestrator", cfg.get_budget("orchestrator")),
)
extra_tasks = []
if os.getenv("SCHEDULER_ENABLED", "true").lower() == "true":
    job_store = PostgresJobRunStore(db_url)
    poll_sec = float(os.getenv("SCHEDULER_INTERVAL_SECONDS", "30"))
    extra_tasks.append(lambda: scheduler_loop(bus=bus, store=job_store, interval_seconds=poll_sec))
app = create_agent_service(agent, extra_tasks=extra_tasks)
