"""Phase 1 Critical security tests covering C1 through C7."""

from __future__ import annotations

import os
import ssl
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from scripts.check_secret_scope import validate_compose_secrets
from services.approval_gateway.app import create_app as create_approval_app
from services.dashboard.app import create_app as create_dashboard_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.email_imap_smtp import (
    ImapSmtpConfig,
    ImapSmtpEmailConnector,
    build_tls_context,
)
from services.mcp_gateway.tokens import (
    InMemoryConsumedTokenStore,
    issue_agent_token,
    issue_approval_token,
    verify_approval_token,
)
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.secrets import require_secret


def test_c5_fail_closed_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APPROVAL_GATEWAY_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="missing"):
        require_secret("APPROVAL_GATEWAY_SECRET")

    monkeypatch.setenv("APPROVAL_GATEWAY_SECRET", "change_me_to_something_long_enough_for_32")
    with pytest.raises(RuntimeError, match="placeholder"):
        require_secret("APPROVAL_GATEWAY_SECRET")

    monkeypatch.setenv("APPROVAL_GATEWAY_SECRET", "short")
    with pytest.raises(RuntimeError, match="at least 32"):
        require_secret("APPROVAL_GATEWAY_SECRET")


def test_c4_approval_token_binding_and_single_use() -> None:
    store = InMemoryConsumedTokenStore()
    args = {"to": "client@example.sg", "subject": "Proposal", "body": "Hello"}
    tok = issue_approval_token(
        approval_id="app-1",
        agent_id="finance",
        tool_name="email.send",
        arguments=args,
        ttl_seconds=60,
    )
    assert tok.startswith("v1.")

    # Argument tampering rejected
    ok, reason = verify_approval_token(
        tok,
        agent_id="finance",
        tool_name="email.send",
        arguments={"to": "attacker@evil.example", "subject": "Proposal", "body": "Hello"},
        consumed_store=store,
    )
    assert not ok
    assert reason == "arguments_mismatch"

    # Wrong tool rejected
    ok, reason = verify_approval_token(
        tok, agent_id="finance", tool_name="accounting.log_expense", arguments=args
    )
    assert not ok
    assert reason == "tool_mismatch"

    # Wrong agent rejected
    ok, reason = verify_approval_token(
        tok, agent_id="scheduler", tool_name="email.send", arguments=args
    )
    assert not ok
    assert reason == "agent_mismatch"

    # Valid first use succeeds
    ok, reason = verify_approval_token(
        tok, agent_id="finance", tool_name="email.send", arguments=args, consumed_store=store
    )
    assert ok and reason == "ok"

    # Replay rejected
    ok, reason = verify_approval_token(
        tok, agent_id="finance", tool_name="email.send", arguments=args, consumed_store=store
    )
    assert not ok
    assert reason == "token_replayed"

    # Expired token rejected
    expired = issue_approval_token(
        approval_id="app-2",
        agent_id="finance",
        tool_name="email.send",
        arguments=args,
        ttl_seconds=-5,
    )
    ok, reason = verify_approval_token(
        expired, agent_id="finance", tool_name="email.send", arguments=args
    )
    assert not ok
    assert reason == "token_expired"


def test_c3_mcp_gateway_requires_bearer_and_blocks_impersonation() -> None:
    client = TestClient(create_mcp_app(audit_logger=InMemoryAuditLogger()))
    # No bearer -> 401
    r1 = client.post(
        "/tools/call",
        json={"agent_id": "finance", "trace_id": "t1", "tool_name": "accounting.list_invoices"},
    )
    assert r1.status_code == 401

    # Valid scheduler token claiming agent_id="finance" -> 403
    sched_tok = issue_agent_token("scheduler")
    r2 = client.post(
        "/tools/call",
        headers={"Authorization": f"Bearer {sched_tok}"},
        json={"agent_id": "finance", "trace_id": "t1", "tool_name": "accounting.list_invoices"},
    )
    assert r2.status_code == 403


def test_c1_approval_gateway_split_credentials_and_telegram_webhook() -> None:
    client = TestClient(create_approval_app(audit_logger=InMemoryAuditLogger()))
    create_tok = os.environ["APPROVAL_CREATE_TOKEN"]
    reviewer_tok = os.environ["APPROVAL_REVIEWER_TOKEN"]
    tg_secret = os.environ["TELEGRAM_WEBHOOK_SECRET"]

    # Unauthenticated GET /approvals -> 401
    assert client.get("/approvals").status_code == 401

    # Agent creates approval with create token
    created = client.post(
        "/approvals",
        headers={"Authorization": f"Bearer {create_tok}"},
        json={
            "trace_id": "t1",
            "agent_id": "finance",
            "action_type": "email.send",
            "summary": "Send invoice",
            "draft_payload": {"to": "ap@client.sg", "subject": "Inv"},
        },
    )
    assert created.status_code == 200
    aid = created.json()["approval_id"]

    # Agent with create token CANNOT approve its own request -> 403
    self_approve = client.post(
        f"/approvals/{aid}/decide",
        headers={"Authorization": f"Bearer {create_tok}"},
        json={"decision": "approved", "reviewer": "Spoofed"},
    )
    assert self_approve.status_code == 403

    # Telegram webhook with wrong secret -> 401
    bad_tg = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        json={
            "callback_query": {
                "from": {"id": 123456789},
                "message": {"chat": {"id": 123456789}},
                "data": f"approve:{aid}",
            }
        },
    )
    assert bad_tg.status_code == 401

    # Telegram webhook with wrong chat_id -> 403
    wrong_chat = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": tg_secret},
        json={
            "callback_query": {
                "from": {"id": 999999},
                "message": {"chat": {"id": 999999}},
                "data": f"approve:{aid}",
            }
        },
    )
    assert wrong_chat.status_code == 403

    # Valid Telegram webhook approves and sets server-derived reviewer
    ok_tg = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": tg_secret},
        json={
            "callback_query": {
                "from": {"id": 123456789},
                "message": {"chat": {"id": 123456789}},
                "data": f"approve:{aid}",
            }
        },
    )
    assert ok_tg.status_code == 200
    rec = client.get(
        f"/approvals/{aid}", headers={"Authorization": f"Bearer {reviewer_tok}"}
    ).json()
    assert rec["status"] == "approved"
    assert rec["reviewer"] == "Ian Loe (Telegram)"


def test_c2_compose_secret_scoping() -> None:
    violations = validate_compose_secrets(Path("docker-compose.yml"))
    assert violations == []


def test_c6_dashboard_auth_csrf_lockout_and_allowlist(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "settings.yaml").write_text("practice:\n  timezone: Asia/Singapore\n")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    # Admin disabled by default
    app_disabled = create_dashboard_app(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        config_dir=cfg_dir,
        skills_dir=skills_dir,
    )
    c_disabled = TestClient(app_disabled)
    assert c_disabled.get("/api/overview").status_code == 401
    reviewer_tok = os.environ["APPROVAL_REVIEWER_TOKEN"]
    assert (
        c_disabled.get("/admin", headers={"Authorization": f"Bearer {reviewer_tok}"}).status_code
        == 403
    )

    # Admin enabled: test login, CSRF, lockout, URL allow-list, newline rejection
    app = create_dashboard_app(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        config_dir=cfg_dir,
        skills_dir=skills_dir,
        admin_enabled=True,
    )
    client = TestClient(app)

    # Login with valid password sets session + csrf cookies
    login_res = client.post(
        "/login", data={"password": "StrongTestPass!2026"}, follow_redirects=False
    )
    assert login_res.status_code == 302
    csrf_tok = client.cookies.get("ts_csrf")
    assert csrf_tok

    # State-changing POST without CSRF header -> 403
    no_csrf = client.post("/control/pause-all")
    assert no_csrf.status_code == 403

    # Cross-origin POST -> 403
    cross_origin = client.post(
        "/control/pause-all",
        headers={"X-CSRF-Token": csrf_tok or "", "Origin": "https://evil.example"},
    )
    assert cross_origin.status_code == 403

    # Non-allow-listed LLM base URL -> 400
    bad_url = client.post(
        "/api/admin/llm-config",
        headers={"X-CSRF-Token": csrf_tok or ""},
        json={
            "llm_provider": "openai",
            "llm_model": "gpt-4o",
            "llm_base_url": "https://attacker.evil/v1",
            "governance_llm_provider": "openai",
            "governance_llm_model": "gpt-4o",
        },
    )
    assert bad_url.status_code == 400

    # Newline injection in model -> 400
    bad_nl = client.post(
        "/api/admin/llm-config",
        headers={"X-CSRF-Token": csrf_tok or ""},
        json={
            "llm_provider": "anthropic",
            "llm_model": "claude-sonnet-4-6\nEVIL=1",
            "governance_llm_provider": "openai",
            "governance_llm_model": "gpt-4o",
        },
    )
    assert bad_nl.status_code == 400

    # 5 failed logins trigger lockout (429)
    c_lock = TestClient(app)
    for _ in range(5):
        assert c_lock.post("/login", data={"password": "wrong"}).status_code == 401
    assert c_lock.post("/login", data={"password": "StrongTestPass!2026"}).status_code == 429


@pytest.mark.asyncio
async def test_c7_email_tls_context_enforced() -> None:
    ctx = build_tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2

    cfg = ImapSmtpConfig(
        imap_host="imap.ionos.com",
        imap_port=993,
        smtp_host="smtp.ionos.com",
        smtp_port=587,
        smtp_use_starttls=True,
        username="ian@tacticssolutions.sg",
        password="pw",
        from_name="Ian",
        from_address="ian@tacticssolutions.sg",
    )
    conn = ImapSmtpEmailConnector(cfg)

    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp
    mock_smtp.has_extn.return_value = False
    with (
        patch("services.mcp_gateway.email_imap_smtp.smtplib.SMTP", return_value=mock_smtp),
        pytest.raises(RuntimeError, match="STARTTLS"),
    ):
        await conn.send({"to": "a@b.sg", "subject": "Hi", "body": "Hello"})
