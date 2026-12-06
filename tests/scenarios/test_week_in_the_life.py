"""Phase 5 synthetic 'week in the life' scenario simulator for Tactics Solutions."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from agents.content.agent import ContentAgent
from agents.crm.agent import CRMAgent
from agents.enquiry.agent import EnquiryAgent
from agents.finance.agent import FinanceAgent
from agents.governance.agent import GovernanceAgent
from agents.orchestrator.agent import OrchestratorAgent
from agents.proposals.agent import ProposalsAgent
from agents.scheduler.agent import SchedulerAgent
from services.approval_gateway.app import create_app as create_approval_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.tokens import issue_agent_token
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.bus import MessageBus
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")


@pytest.mark.asyncio
async def test_week_in_the_life_simulator() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    fake_redis = FakeRedis()
    bus = MessageBus(fake_redis)  # type: ignore[arg-type]
    now = datetime.now(tz=SGT)

    state = ConnectorState(
        emails={
            "mon-1": {
                "id": "mon-1",
                "from": "director@temasek-partner.sg",
                "subject": "Agentic AI Workshop",
                "body": "Looking for a 1-day workshop in Singapore for 15 leaders.",
                "read": False,
            }
        },
        invoices=[
            {
                "id": "INV-2026-010",
                "client_name": "Pacific Insure",
                "client_email": "ap@pacific.sg",
                "status": "unpaid",
                "currency": "SGD",
                "total": 8720.0,
                "due_date": (now - timedelta(days=15)).isoformat(),
            }
        ],
    )
    _, handlers = build_stateful_handlers(state)
    mcp_app = create_mcp_app(settings=cfg, audit_logger=audit, handlers=handlers)
    approval_app = create_approval_app(audit_logger=audit)
    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )

    enquiry = EnquiryAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="enquiry",
            provider=MockLLMProvider(
                json.dumps(
                    {
                        "category": "training",
                        "organisation": "Temasek Partner SG",
                        "contact_name": "Mei Ling",
                        "contact_email": "director@temasek-partner.sg",
                        "need": "1-day Agentic AI workshop",
                        "budget_signals": "SGD 15,000",
                        "dates": "Q1 2027",
                        "urgency": "medium",
                        "meeting_requested": True,
                        "proposed_next_step": "Discovery call",
                        "draft_reply": "Dear Mei Ling, thank you for your enquiry.",
                    }
                )
            ),
            model="mock",
        ),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("enquiry"),
    )
    orchestrator = OrchestratorAgent(
        bus=bus,
        settings=cfg,
        llm_client=LLMClient(
            agent_id="orchestrator",
            provider=MockLLMProvider("Weekly summary: 1 workshop enquiry, 1 overdue chaser."),
            model="mock",
        ),
        audit_logger=audit,
    )
    crm = CRMAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="crm", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("crm"),
    )
    scheduler = SchedulerAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="scheduler", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("scheduler"),
    )
    proposals = ProposalsAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="proposals", provider=MockLLMProvider("A4 SOW"), model="mock"
        ),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("proposals"),
    )
    finance = FinanceAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="finance", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("finance"),
    )
    content = ContentAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="content", provider=MockLLMProvider("LinkedIn draft."), model="mock"
        ),
        audit_logger=audit,
        approval_http=approval_http,
    )
    governance = GovernanceAgent(
        redis_client=fake_redis,  # type: ignore[arg-type]
        settings=cfg,
        llm_client=LLMClient(agent_id="governance", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
    )

    # Monday: Enquiry -> Orchestrator -> CRM + Scheduler
    triage = await enquiry.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="enquiry",
            task_type="triage_enquiry",
            payload={"message_id": "mon-1"},
        )
    )
    await orchestrator.run_task(
        TaskMessage(
            source_agent="enquiry",
            target_agent="orchestrator",
            task_type="route_tasks",
            payload={"tasks": triage["downstream_tasks"]},
        )
    )
    await crm.run_task(orchestrator.routed_tasks[0])
    await scheduler.run_task(orchestrator.routed_tasks[1])

    # Wednesday: Proposal + Invoice
    await proposals.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="proposals",
            task_type="draft_proposal",
            payload={"client_name": "Temasek Partner SG", "scope": "1-day AI Workshop"},
        )
    )
    await finance.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="finance",
            task_type="draft_invoice",
            payload={"client_name": "Temasek Partner SG", "subtotal": 15000.0},
        )
    )

    # Thursday: Overdue chaser + LinkedIn draft
    await finance.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="finance",
            task_type="check_overdue_invoices",
        )
    )
    await content.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="content",
            task_type="draft_linkedin_post",
            payload={"topic": "Agentic AI Risk"},
        )
    )

    # Friday: Governance audit + Weekly summary
    gov_res = await governance.run_task(
        TaskMessage(
            source_agent="system",
            target_agent="governance",
            task_type="audit_review",
            payload={"events": audit.events},
        )
    )
    assert gov_res["paused_agents"] == []

    summary = await orchestrator.run_task(
        TaskMessage(
            source_agent="system",
            target_agent="orchestrator",
            task_type="weekly_summary",
            payload={"items": ["1 workshop enquiry", "1 overdue chaser", "1 proposal"]},
        )
    )
    assert summary["status"] == "ok"
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}
    assert (await approval_http.get("/approvals", headers=reviewer_hdr)).json()["count"] == 7

    await mcp_http.aclose()
    await approval_http.aclose()
