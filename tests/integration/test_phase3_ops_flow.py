"""Phase 3 integration tests: Finance, Proposals and Contracts, Training Operations."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from agents.finance.agent import FinanceAgent, calculate_gst_totals
from agents.proposals.agent import ProposalsAgent, detect_non_standard_terms
from agents.training_ops.agent import TrainingOpsAgent
from services.approval_gateway.app import create_app as create_approval_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.tokens import issue_agent_token

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")


def test_gst_and_overseas_calculations() -> None:
    sg = calculate_gst_totals(10000.0, currency="SGD", is_overseas=False, gst_rate=0.09)
    assert sg == {
        "currency": "SGD",
        "subtotal": 10000.0,
        "gst_rate": 0.09,
        "gst_amount": 900.0,
        "total": 10900.0,
    }
    us = calculate_gst_totals(10000.0, currency="SGD", is_overseas=True, gst_rate=0.09)
    assert us == {
        "currency": "USD",
        "subtotal": 10000.0,
        "gst_rate": 0.0,
        "gst_amount": 0.0,
        "total": 10000.0,
    }


def test_non_standard_term_detection() -> None:
    clauses = "Client requires unlimited liability and Net 90 payment terms."
    flags = detect_non_standard_terms(clauses)
    assert "unlimited_liability" in flags
    assert "extended_payment_terms" in flags


@pytest.mark.asyncio
async def test_phase3_finance_proposals_and_training_ops() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    now = datetime.now(tz=SGT)
    state = ConnectorState(
        invoices=[
            {
                "id": "INV-2026-001",
                "client_name": "Meridian Bank",
                "client_email": "ap@meridianbank.sg",
                "status": "paid",
                "currency": "SGD",
                "total": 10900.0,
            },
            {
                "id": "INV-2026-002",
                "client_name": "Harbour Logistics",
                "client_email": "finance@harbour.sg",
                "status": "unpaid",
                "currency": "SGD",
                "total": 5450.0,
                "due_date": (now - timedelta(days=18)).isoformat(),
            },
        ]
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

    finance = FinanceAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="finance", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("finance"),
    )
    proposals = ProposalsAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="proposals",
            provider=MockLLMProvider("Executive AI Governance Programme for Meridian Bank."),
            model="mock",
        ),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("proposals"),
    )
    training = TrainingOpsAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="training_ops", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("training_ops"),
    )

    # 1. Finance: draft SGD invoice (9% GST), check overdue (18d -> firm), forecast
    inv_res = await finance.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="finance",
            task_type="draft_invoice",
            payload={"client_name": "Meridian Bank", "subtotal": 12000.0},
        )
    )
    assert inv_res["totals"]["gst_amount"] == 1080.0
    assert inv_res["totals"]["total"] == 13080.0

    overdue_res = await finance.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="finance",
            task_type="check_overdue_invoices",
        )
    )
    assert overdue_res["count"] == 1
    assert overdue_res["chasers"][0]["tone"] == "firm"

    forecast = await finance.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="finance",
            task_type="monthly_forecast",
            payload={"pipeline": [{"value_sgd": 20000.0, "probability": 0.5}]},
        )
    )
    assert forecast["confirmed_sgd"] == 10900.0
    assert forecast["weighted_pipeline_sgd"] == 10000.0

    # 2. Proposals: A4 proposal + non-standard terms flagging
    prop_res = await proposals.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="proposals",
            task_type="draft_proposal",
            payload={
                "client_name": "Meridian Bank",
                "scope": "Board AI Governance Briefing",
                "client_terms": "Standard NDA plus Net 60 payment terms.",
            },
        )
    )
    assert prop_res["page_size"] == "A4"
    assert "extended_payment_terms" in prop_res["flagged_terms"]

    # 3. Training Ops: joining instructions + A4 certificates (only attended=True)
    join_res = await training.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="training_ops",
            task_type="send_joining_instructions",
            payload={
                "course_title": "Agentic AI Governance",
                "participants": [{"name": "Alice Tan", "email": "alice@example.sg"}],
            },
        )
    )
    assert join_res["participant_count"] == 1

    cert_res = await training.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="training_ops",
            task_type="draft_certificates",
            payload={
                "course_title": "Agentic AI Governance",
                "attendees": [
                    {"name": "Alice Tan", "attended": True},
                    {"name": "Bob Lim", "attended": False},
                ],
            },
        )
    )
    assert cert_res["count"] == 1

    # Verify all 5 external/draft items landed in approval queue
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}
    approvals = (await approval_http.get("/approvals", headers=reviewer_hdr)).json()["approvals"]
    assert len(approvals) == 5

    await mcp_http.aclose()
    await approval_http.aclose()
