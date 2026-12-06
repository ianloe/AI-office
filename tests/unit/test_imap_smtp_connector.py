"""Unit tests for IONOS IMAP/SMTP email connector and Admin Console email config."""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from services.dashboard.app import create_app
from services.mcp_gateway.email_imap_smtp import ImapSmtpConfig, ImapSmtpEmailConnector
from tests.unit.test_budgets_and_bus import FakeRedis


def _sample_rfc822() -> bytes:
    msg = EmailMessage()
    msg["From"] = "Wei Ming <wei.ming@meridianbank.sg>"
    msg["To"] = "enquiries@tacticssolutions.sg"
    msg["Subject"] = "AI Governance Workshop Enquiry"
    msg["Date"] = "Sun, 6 Dec 2026 10:00:00 +0800"
    msg.set_content("Hello Ian, please send details for a board briefing in Singapore.")
    return msg.as_bytes()


def _ionos_cfg() -> ImapSmtpConfig:
    return ImapSmtpConfig(
        imap_host="imap.ionos.com",
        imap_port=993,
        smtp_host="smtp.ionos.com",
        smtp_port=587,
        smtp_use_starttls=True,
        username="enquiries@tacticssolutions.sg",
        password="test-app-password",
        from_name="Ian Loe (Tactics Solutions)",
        from_address="enquiries@tacticssolutions.sg",
    )


@pytest.mark.asyncio
async def test_imap_list_unread_and_read_message() -> None:
    raw = _sample_rfc822()
    mock_imap = MagicMock()
    mock_imap.__enter__.return_value = mock_imap
    mock_imap.uid.side_effect = [
        ("OK", [b"101"]),
        ("OK", [(b"101 (BODY[] {200})", raw)]),
        ("OK", [(b"101 (RFC822 {200})", raw)]),
    ]

    with patch("services.mcp_gateway.email_imap_smtp.imaplib.IMAP4_SSL", return_value=mock_imap):
        conn = ImapSmtpEmailConnector(_ionos_cfg())
        unread = await conn.list_unread({"limit": 10})
        assert unread["count"] == 1
        assert unread["messages"][0]["id"] == "101"
        assert "board briefing" in unread["messages"][0]["body"]

        read_res = await conn.read_message({"message_id": "101"})
        assert read_res["found"] is True
        assert read_res["message"]["subject"] == "AI Governance Workshop Enquiry"


@pytest.mark.asyncio
async def test_smtp_send_starttls() -> None:
    sent_messages: list[Any] = []
    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp
    mock_smtp.send_message.side_effect = lambda m: sent_messages.append(m)

    with patch("services.mcp_gateway.email_imap_smtp.smtplib.SMTP", return_value=mock_smtp):
        conn = ImapSmtpEmailConnector(_ionos_cfg())
        res = await conn.send(
            {
                "to": "wei.ming@meridianbank.sg",
                "subject": "Re: AI Governance Workshop Enquiry",
                "body": "Dear Wei Ming, thank you for your note.",
            }
        )
        assert res["sent"] is True
        mock_smtp.starttls.assert_called_once()
        mock_smtp.login.assert_called_once_with(
            "enquiries@tacticssolutions.sg", "test-app-password"
        )
        assert len(sent_messages) == 1
        assert sent_messages[0]["To"] == "wei.ming@meridianbank.sg"


def test_admin_console_email_config(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "settings.yaml").write_text("practice:\n  timezone: Asia/Singapore\n")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    env_file = tmp_path / ".env"
    env_file.write_text("")

    app = create_app(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        config_dir=cfg_dir,
        skills_dir=skills_dir,
        env_file=env_file,
    )
    client = TestClient(app)

    res = client.post(
        "/api/admin/email-config",
        json={
            "email_backend": "imap_smtp",
            "imap_host": "imap.ionos.com",
            "imap_port": 993,
            "smtp_host": "smtp.ionos.com",
            "smtp_port": 587,
            "smtp_use_starttls": True,
            "email_username": "ian@tacticssolutions.sg",
            "email_password": "ionos-secret-password",
            "email_from_name": "Ian Loe",
            "email_from_address": "ian@tacticssolutions.sg",
        },
    )
    assert res.status_code == 200
    cfg = res.json()["config"]
    assert cfg["imap_host"] == "imap.ionos.com"
    assert cfg["smtp_host"] == "smtp.ionos.com"
    assert "word" in cfg["email_password_masked"]
    assert "ionos-secret-password" not in cfg["email_password_masked"]
    assert "IMAP_HOST=imap.ionos.com" in env_file.read_text(encoding="utf-8")
