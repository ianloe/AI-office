"""Integration tests across approval-gateway, mcp-gateway, and dashboard."""

from __future__ import annotations

import os

from fastapi.testclient import TestClient
from services.approval_gateway.app import create_app as create_approval_app
from services.dashboard.app import create_app as create_dashboard_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.tokens import issue_agent_token
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger


def test_mcp_gateway_enforces_scopes_and_approval_tokens() -> None:
    audit = InMemoryAuditLogger()
    mcp_client = TestClient(create_mcp_app(audit_logger=audit))
    approval_client = TestClient(create_approval_app(audit_logger=audit))

    enquiry_hdr = {"Authorization": f"Bearer {issue_agent_token('enquiry')}"}
    finance_hdr = {"Authorization": f"Bearer {issue_agent_token('finance')}"}
    create_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_CREATE_TOKEN']}"}
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}

    assert mcp_client.get("/health").status_code == 200
    assert approval_client.get("/health").status_code == 200

    # 1. Scope violation: enquiry agent cannot call accounting tool
    denied_scope = mcp_client.post(
        "/tools/call",
        headers=enquiry_hdr,
        json={
            "agent_id": "enquiry",
            "trace_id": "trace-1",
            "tool_name": "accounting.create_draft_invoice",
            "arguments": {"amount_sgd": 5000},
        },
    )
    assert denied_scope.status_code == 403

    # 2. Missing approval token: enquiry cannot send email without approval
    denied_unapproved = mcp_client.post(
        "/tools/call",
        headers=enquiry_hdr,
        json={
            "agent_id": "enquiry",
            "trace_id": "trace-1",
            "tool_name": "email.send",
            "arguments": {"to": "client@example.sg", "subject": "Proposal"},
        },
    )
    assert denied_unapproved.status_code == 403

    # 3. Create approval for finance -> Ian approves -> mcp-gateway accepts bound approval_token
    args = {"to": "client@example.sg", "subject": "Re: AI Governance"}
    created = approval_client.post(
        "/approvals",
        headers=create_hdr,
        json={
            "trace_id": "trace-1",
            "agent_id": "finance",
            "action_type": "email.send",
            "autonomy_level": "L1",
            "summary": "Send invoice to Acme SG",
            "draft_payload": args,
        },
    )
    assert created.status_code == 200
    approval_id = created.json()["approval_id"]

    decided = approval_client.post(
        f"/approvals/{approval_id}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved"},
    )
    assert decided.status_code == 200
    token = decided.json()["approval_token"]
    assert token

    allowed = mcp_client.post(
        "/tools/call",
        headers=finance_hdr,
        json={
            "agent_id": "finance",
            "trace_id": "trace-1",
            "tool_name": "email.send",
            "arguments": args,
            "approval_token": token,
        },
    )
    assert allowed.status_code == 200
    assert allowed.json()["ok"] is True


def test_dashboard_health_and_pause_controls() -> None:
    fake_redis = FakeRedis()
    client = TestClient(create_dashboard_app(redis_client=fake_redis))  # type: ignore[arg-type]
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}

    assert client.get("/health").status_code == 200
    home_html = client.get("/", headers=reviewer_hdr).text
    assert "TS-Office Control Centre" in home_html
    assert "/static/ts-office-banner.jpg" in home_html
    assert client.get("/static/ts-office-banner.jpg").status_code == 200

    assert client.post("/control/pause-all", headers=reviewer_hdr).json()["paused_all"] is True
    assert client.get("/api/overview", headers=reviewer_hdr).json()["paused_all"] is True

    assert client.post("/control/resume-all", headers=reviewer_hdr).json()["paused_all"] is False
    assert client.get("/api/overview", headers=reviewer_hdr).json()["paused_all"] is False
