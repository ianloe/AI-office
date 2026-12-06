"""Phase 5 load and failure tests: concurrent enquiries, pause-all, and budget cutoff."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from agents.enquiry.agent import EnquiryAgent
from services.approval_gateway.app import create_app as create_approval_app
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.budgets import PAUSE_ALL_KEY, AgentPausedError, BudgetAndControlGuard
from ts_agent_core.config import BudgetLimit, get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import TaskMessage


@pytest.mark.asyncio
async def test_concurrent_enquiry_burst_and_pause_all_cutoff() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    fake_redis = FakeRedis()
    approval_app = create_approval_app(audit_logger=audit)
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )
    guard = BudgetAndControlGuard(
        fake_redis, "enquiry", BudgetLimit(daily_token_cap=100_000)  # type: ignore[arg-type]
    )
    agent = EnquiryAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="enquiry", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        guard=guard,
        approval_http=approval_http,
    )

    tasks = [
        agent.run_task(
            TaskMessage(
                source_agent="orchestrator",
                target_agent="enquiry",
                task_type="triage_enquiry",
                payload={
                    "email": {
                        "from": f"lead{i}@example.sg",
                        "subject": f"Enquiry {i}",
                        "body": "Interested in AI governance training.",
                    }
                },
            )
        )
        for i in range(25)
    ]
    results = await asyncio.gather(*tasks)
    assert len(results) == 25
    assert all(r["status"] == "triaged" for r in results)

    # Activate global pause-all -> next task must fail immediately
    fake_redis.set(PAUSE_ALL_KEY, "1")
    with pytest.raises(AgentPausedError):
        await agent.run_task(
            TaskMessage(
                source_agent="orchestrator",
                target_agent="enquiry",
                task_type="triage_enquiry",
                payload={"email": {"from": "a@b.sg", "subject": "Hi", "body": "Hello"}},
            )
        )

    await approval_http.aclose()
