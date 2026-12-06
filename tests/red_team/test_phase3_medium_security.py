"""Phase 3 Medium-severity security tests covering M2, M3, and M7."""

from __future__ import annotations

import os
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from services.approval_gateway.app import create_app as create_approval_app
from services.mcp_gateway.web_fetch import safe_fetch_url

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.logging import redact_secrets_processor


def test_m2_body_size_limit_metrics_token_and_prod_docs_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TS_ENV", "production")
    monkeypatch.setenv("METRICS_TOKEN", "metrics-secret-token-32chars-min-0001")
    client = TestClient(create_approval_app(audit_logger=InMemoryAuditLogger()))

    # /docs and /openapi.json disabled in production
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    # /metrics protected by METRICS_TOKEN
    assert client.get("/metrics").status_code == 401
    assert (
        client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {os.environ['METRICS_TOKEN']}"},
        ).status_code
        == 200
    )

    # Oversized Content-Length rejected -> 413
    r_big = client.post(
        "/approvals",
        headers={"Content-Length": "5000000"},
        content=b"{}",
    )
    assert r_big.status_code == 413


def test_m3_log_redaction_strips_telegram_token_bearer_and_api_keys() -> None:
    event = {
        "event": "http_request",
        "url": "https://api.telegram.org/bot123456:ABCdefGHIjklMNOpqrSTUvwxYZ12345/sendMessage",
        "authorization": "Bearer super-secret-jwt-token",
        "note": "Key sk-ant-api03-secretvalue123456 failed",
    }
    cleaned = redact_secrets_processor(None, "info", event)
    assert "123456:ABCdef" not in cleaned["url"]
    assert "bot[REDACTED_TELEGRAM_TOKEN]" in cleaned["url"]
    assert cleaned["authorization"] == "[REDACTED]"
    assert "sk-ant-api03" not in cleaned["note"]


@pytest.mark.asyncio
async def test_m7_ssrf_blocks_http_private_loopback_and_metadata_ips() -> None:
    # Plain HTTP rejected
    with pytest.raises(ValueError, match="https://"):
        await safe_fetch_url("http://example.com")

    # Loopback / private / cloud metadata IP rejected
    for blocked_ip in ("127.0.0.1", "169.254.169.254", "10.0.0.5", "192.168.1.1"):
        fake_addr = [(2, 1, 6, "", (blocked_ip, 443))]
        with (
            patch("services.mcp_gateway.web_fetch.socket.getaddrinfo", return_value=fake_addr),
            pytest.raises(ValueError, match="Blocked non-public IP"),
        ):
            await safe_fetch_url("https://internal.example.com/secret")

    # Public IP succeeds and sanitises HTML through quarantine
    public_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<p>MAS Guidelines</p><script>evil()</script>",
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as mock_http:
        with patch("services.mcp_gateway.web_fetch.socket.getaddrinfo", return_value=public_addr):
            res = await safe_fetch_url("https://www.mas.gov.sg/news", client=mock_http)
            assert "MAS Guidelines" in res["content"]
            assert "evil()" not in res["content"]
