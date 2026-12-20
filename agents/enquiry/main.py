"""Container entrypoint for Enquiry Agent."""

from __future__ import annotations

import os

import redis

from agents.enquiry.agent import EnquiryAgent
from agents.enquiry.poller import PostgresProcessedEmailStore, mail_poll_loop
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
agent = EnquiryAgent(
    settings=cfg,
    llm_client=LLMClient.from_config(
        agent_id="enquiry", provider_name=cfg.llm_provider, model=cfg.llm_model
    ),
    audit_logger=AuditLogger(db_url),
    guard=BudgetAndControlGuard(r_client, "enquiry", cfg.get_budget("enquiry")),
)
extra_tasks = []
if os.getenv("MAIL_POLL_ENABLED", "true").lower() == "true":
    email_store = PostgresProcessedEmailStore(db_url)
    poll_sec = float(os.getenv("MAIL_POLL_INTERVAL_SECONDS", "60"))
    extra_tasks.append(
        lambda: mail_poll_loop(
            agent=agent, bus=bus, store=email_store, interval_seconds=poll_sec
        )
    )
app = create_agent_service(agent, extra_tasks=extra_tasks)
