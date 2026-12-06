"""Shared pytest fixtures setting strong ephemeral test secrets."""

from __future__ import annotations

import os

import pytest

from ts_agent_core.secrets import hash_password


@pytest.fixture(autouse=True)
def _test_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Populate strong ephemeral secrets for tests (never real credentials)."""
    monkeypatch.setenv("MCP_GATEWAY_TOKEN_SECRET", "test-mcp-gateway-secret-32chars-min-001")
    monkeypatch.setenv("APPROVAL_GATEWAY_SECRET", "test-approval-gateway-secret-32chars-002")
    monkeypatch.setenv("BUS_SIGNING_SECRET", "test-bus-signing-secret-32chars-min-007")
    monkeypatch.setenv("APPROVAL_CREATE_TOKEN", "test-approval-create-token-32chars-003")
    monkeypatch.setenv("APPROVAL_REVIEWER_TOKEN", "test-approval-reviewer-token-32chars-004")
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET", "test-dashboard-session-secret-32chars-005")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test-telegram-webhook-secret-32chars-006")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", "123456789")
    monkeypatch.setenv(
        "DASHBOARD_ADMIN_PASSWORD_HASH",
        hash_password("StrongTestPass!2026", salt=b"0123456789abcdef"),
    )
    os.environ.setdefault("APPROVAL_TOKEN_TTL_SECONDS", "3600")
