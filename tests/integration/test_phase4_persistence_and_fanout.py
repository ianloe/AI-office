"""Phase 4 tests: multi-recipient joining instructions fan-out, registrations, content, KB."""

from __future__ import annotations

import os

import httpx
import pytest
from agents.content.agent import ContentAgent
from agents.knowledge.agent import KnowledgeAgent
from agents.training_ops.agent import TrainingOpsAgent
from services.approval_gateway.app import create_app as create_approval_app
from services.approval_gateway.store import InMemoryApprovalStore
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider, deterministic_embedding
from ts_agent_core.models import ApprovalStatus, TaskMessage


@pytest.mark.asyncio
async def test_joining_instructions_multi_recipient_fanout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_ALLOWLIST", "p1@example.sg,p2@example.sg")
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    store = InMemoryApprovalStore()
    state = ConnectorState()
    _, handlers = build_stateful_handlers(state)

    mcp_app = create_mcp_app(settings=cfg, audit_logger=audit, handlers=handlers)
    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    approval_app = create_approval_app(
        audit_logger=audit, store=store, start_executor_loop=True, mcp_http=mcp_http
    )
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )

    training = TrainingOpsAgent(
        database_url="",
        settings=cfg,
        llm_client=LLMClient(agent_id="training_ops", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        approval_http=approval_http,
    )
    reg_res = await training.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="training_ops",
            task_type="process_registration",
            payload={
                "course_title": "AI Governance Workshop",
                "name": "Alice",
                "email": "p1@example.sg",
                "organisation": "Meridian",
            },
        )
    )
    assert reg_res["status"] == "registered"

    queued = await training.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="training_ops",
            task_type="send_joining_instructions",
            payload={
                "course_title": "AI Governance Workshop",
                "participants": [
                    {"name": "Alice", "email": "p1@example.sg"},
                    {"name": "Bob", "email": "p2@example.sg"},
                ],
            },
        )
    )
    aid = queued["approval_id"]
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}
    decided = await approval_http.post(
        f"/approvals/{aid}/decide", headers=reviewer_hdr, json={"decision": "approved"}
    )
    assert decided.status_code == 200
    assert decided.json()["status"] == ApprovalStatus.EXECUTED.value
    assert [m["to"] for m in state.sent_emails] == ["p1@example.sg", "p2@example.sg"]

    await approval_http.aclose()
    await mcp_http.aclose()


@pytest.mark.asyncio
async def test_content_handlers_and_kb_embedding_isolation() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    approval_app = create_approval_app(audit_logger=audit)
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )
    content = ContentAgent(
        database_url="",
        settings=cfg,
        llm_client=LLMClient(
            agent_id="content", provider=MockLLMProvider("Bio text"), model="mock"
        ),
        audit_logger=audit,
        approval_http=approval_http,
    )
    bio = await content.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="content",
            task_type="draft_speaker_bio",
            payload={"topic": "MAS Keynote"},
        )
    )
    assert bio["format"] == "speaker_bio"
    cal = await content.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="content",
            task_type="update_calendar",
            payload={
                "topic": "Q1 Newsletter",
                "format": "newsletter",
                "scheduled_date": "2027-01-10",
            },
        )
    )
    assert cal["status"] == "calendar_updated"
    assert len(content.calendar) == 2

    kb = KnowledgeAgent(
        database_url="",
        settings=cfg,
        llm_client=LLMClient(agent_id="knowledge", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
    )
    await kb.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="knowledge",
            task_type="index_document",
            payload={"client_id": "client_a", "title": "Secret A", "content": "Confidential A"},
        )
    )
    res_b = await kb.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="knowledge",
            task_type="search_kb",
            payload={"client_id": "client_b", "query": "confidential"},
        )
    )
    assert res_b["count"] == 0
    vec = deterministic_embedding("AI governance MAS Singapore")
    assert len(vec) == 1536

    await approval_http.aclose()
