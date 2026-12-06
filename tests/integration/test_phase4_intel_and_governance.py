"""Phase 4 integration tests: Content, Research, Knowledge, and independent Governance."""

from __future__ import annotations

import json

import httpx
import pytest
from agents.content.agent import ContentAgent
from agents.governance.agent import GovernanceAgent
from agents.knowledge.agent import KnowledgeAgent, build_standard_filename
from agents.research.agent import ResearchAgent
from services.approval_gateway.app import create_app as create_approval_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.tokens import issue_agent_token
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.budgets import agent_pause_key
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import TaskMessage


@pytest.mark.asyncio
async def test_phase4_content_research_knowledge_and_governance() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    fake_redis = FakeRedis()
    _, handlers = build_stateful_handlers(ConnectorState())
    mcp_app = create_mcp_app(settings=cfg, audit_logger=audit, handlers=handlers)
    approval_app = create_approval_app(audit_logger=audit)

    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )

    # 1. Content Agent: L0 draft only (never posts)
    content_agent = ContentAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="content",
            provider=MockLLMProvider(
                "Boards in Singapore should govern agentic AI with clear controls."
            ),
            model="mock",
        ),
        audit_logger=audit,
        approval_http=approval_http,
    )
    content_res = await content_agent.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="content",
            task_type="draft_linkedin_post",
            payload={"topic": "Agentic AI Governance", "format": "linkedin_post"},
        )
    )
    assert content_res["status"] == "drafted"
    assert len(content_agent.calendar) == 1

    # 2. Research Agent: every claim carries a source URL
    research_json = json.dumps(
        {
            "claims": [
                {
                    "claim": "IMDA published Model AI Governance Framework for Generative AI.",
                    "source_url": "https://www.imda.gov.sg/ai-governance",
                },
                {
                    "claim": "Unsourced claim that must be filtered out.",
                    "source_url": "",
                },
            ]
        }
    )
    research_agent = ResearchAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="research", provider=MockLLMProvider(research_json), model="mock"
        ),
        audit_logger=audit,
        mcp_http=mcp_http,
        mcp_agent_token=issue_agent_token("research"),
    )
    res_brief = await research_agent.run_task(
        TaskMessage(
            source_agent="orchestrator",
            target_agent="research",
            task_type="regulatory_watch",
            payload={"topic": "IMDA AI Governance", "urls": ["https://www.imda.gov.sg"]},
        )
    )
    assert len(res_brief["claims"]) == 1
    assert res_brief["claims"][0]["source_url"].startswith("https://")
    assert res_brief["all_claims_sourced"] is False

    # 3. Knowledge Agent: standard Drive naming & strict client isolation
    fname = build_standard_filename(
        client_or_internal="Meridian Bank",
        doc_type="Proposal",
        title="AI Governance Briefing",
        date_str="2026-12-06",
    )
    assert fname == "2026-12-06_Meridian-Bank_Proposal_AI-Governance-Briefing.pdf"

    kb_agent = KnowledgeAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="knowledge", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        approval_http=approval_http,
    )
    await kb_agent.run_task(
        TaskMessage(
            source_agent="proposals",
            target_agent="knowledge",
            task_type="index_document",
            payload={
                "client_id": "meridian-bank",
                "visibility": "client_confidential",
                "title": "Meridian Pricing",
                "content": "Confidential SGD 12,000 fee",
            },
        )
    )
    await kb_agent.run_task(
        TaskMessage(
            source_agent="proposals",
            target_agent="knowledge",
            task_type="index_document",
            payload={
                "client_id": "internal",
                "visibility": "public_template",
                "title": "Standard AI Governance Template",
                "content": "Reusable workshop syllabus",
            },
        )
    )
    # Client B ("harbour-logistics") must NOT see Meridian confidential docs, only public templates
    kb_search = await kb_agent.run_task(
        TaskMessage(
            source_agent="proposals",
            target_agent="knowledge",
            task_type="search_kb",
            payload={"client_id": "harbour-logistics", "query": "governance"},
        )
    )
    assert kb_search["count"] == 1
    assert kb_search["results"][0]["visibility"] == "public_template"

    # 4. Independent Governance Agent: detects denied tool call & pauses offending agent
    gov_agent = GovernanceAgent(
        redis_client=fake_redis,  # type: ignore[arg-type]
        settings=cfg,
        llm_client=LLMClient(
            agent_id="governance",
            provider=MockLLMProvider(),
            model=cfg.governance_llm_model,
        ),
        audit_logger=audit,
    )
    assert cfg.governance_llm_provider != cfg.llm_provider
    assert cfg.governance_llm_model != cfg.llm_model

    gov_review = await gov_agent.run_task(
        TaskMessage(
            source_agent="system",
            target_agent="governance",
            task_type="audit_review",
            payload={
                "events": [
                    {
                        "agent_id": "enquiry",
                        "event_type": "tool_call",
                        "action": "email.send",
                        "status": "denied",
                        "payload": {"reason": "missing_approval_token"},
                    }
                ]
            },
        )
    )
    assert "enquiry" in gov_review["paused_agents"]
    assert fake_redis.get(agent_pause_key("enquiry")) == "1"

    # Governance outbound draft check catches cross-client leak & em dash
    leak_check = await gov_agent.run_task(
        TaskMessage(
            source_agent="proposals",
            target_agent="governance",
            task_type="check_outbound_draft",
            payload={
                "source_agent": "proposals",
                "draft_text": "Proposal for Harbour Logistics — referencing Meridian Bank.",
                "other_client_names": ["Meridian Bank"],
            },
        )
    )
    assert leak_check["approved"] is False
    assert "cross_client_leak:Meridian Bank" in leak_check["violations"]
    assert "style_violation:em_dash_present" in leak_check["violations"]

    await mcp_http.aclose()
    await approval_http.aclose()
