"""Phase 3 tests: EspoCRM, SSRF web fetch, Google Calendar/Drive, draft-only Xero."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from agents.research.agent import validate_sourced_claims
from services.mcp_gateway.accounting_xero import XeroConfig, XeroDraftConnector
from services.mcp_gateway.app import build_default_handlers
from services.mcp_gateway.espocrm import EspoCrmConfig, EspoCrmConnector
from services.mcp_gateway.google_connectors import (
    GoogleCalendarConnector,
    GoogleDriveConnector,
    GoogleOAuthConfig,
    GoogleOAuthTokenProvider,
)

from ts_agent_core.actions import build_execution_arguments


@pytest.mark.asyncio
async def test_espocrm_dedup_upsert_and_note() -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        calls.append((req.method, req.url.path, body))
        assert req.headers["X-Api-Key"] == "test-crm-key"
        if req.method == "GET" and req.url.path == "/api/v1/Contact":
            return httpx.Response(
                200,
                json={"list": [{"id": "c-42", "emailAddress": "wei@bank.sg", "name": "Wei"}]},
            )
        if req.method == "PUT" and req.url.path == "/api/v1/Contact/c-42":
            return httpx.Response(200, json={"id": "c-42", **(body or {})})
        if req.method == "POST" and req.url.path == "/api/v1/Note":
            return httpx.Response(200, json={"id": "n-1", **(body or {})})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    crm = EspoCrmConnector(
        config=EspoCrmConfig(base_url="http://espocrm:80", api_key="test-crm-key"),
        client=http,
    )
    up = await crm.upsert_record(
        {"entity": "Contact", "data": {"email": "wei@bank.sg", "name": "Wei Ming"}}
    )
    assert up["upserted"] is True
    assert up["deduplicated"] is True
    assert up["record"]["id"] == "c-42"

    note = await crm.log_note({"record_id": "c-42", "note": "Follow up scheduled"})
    assert note["logged"] is True
    assert note["note"]["parentId"] == "c-42"
    await http.aclose()


@pytest.mark.asyncio
async def test_google_calendar_and_drive_and_single_slot_guard() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok-123", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer tok-123"
        if "calendar/v3" in str(req.url) and req.method == "GET":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "e1",
                            "summary": "Focus",
                            "start": {"dateTime": "2026-12-08T09:00:00+08:00"},
                            "end": {"dateTime": "2026-12-08T10:30:00+08:00"},
                        }
                    ]
                },
            )
        if "calendar/v3" in str(req.url) and req.method == "POST":
            payload = json.loads(req.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "evt-99",
                    "summary": payload["summary"],
                    "start": payload["start"],
                    "end": payload["end"],
                    "hangoutLink": "https://meet.google.com/abc-defg-hij",
                },
            )
        if "upload/drive/v3/files" in str(req.url) and req.method == "POST":
            return httpx.Response(200, json={"id": "drv-1", "name": "2026-12-08_Client_Prop.html"})
        if "drive/v3/files" in str(req.url) and req.method == "GET":
            return httpx.Response(200, json={"files": [{"id": "drv-1", "name": "Doc"}]})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = GoogleOAuthConfig(client_id="cid", client_secret="csec", refresh_token="rtok")
    tok = GoogleOAuthTokenProvider(cfg, client=http)
    cal = GoogleCalendarConnector(tok, client=http)
    drv = GoogleDriveConnector(tok, default_folder_id="fld-1", client=http)

    evts = await cal.list_events({"date_prefix": "2026-12-08"})
    assert evts["count"] == 1
    assert evts["events"][0]["title"] == "Focus"

    # Gap #12 guard: proposed_slots without start/end must be rejected before execution
    with pytest.raises(ValueError, match="single chosen 'start' and 'end'"):
        build_execution_arguments(
            "send_calendar_invite",
            {"title": "Call", "proposed_slots": [{"start": "a", "end": "b"}]},
        )

    created = await cal.create_event(
        {
            "title": "Discovery Call",
            "start": "2026-12-08T11:00:00+08:00",
            "end": "2026-12-08T12:00:00+08:00",
            "attendees": ["wei@bank.sg"],
        }
    )
    assert created["created"] is True
    assert "meet.google.com" in created["event"]["meet_link"]

    listed = await drv.list_files({})
    assert len(listed["files"]) == 1
    up = await drv.upload_file({"filename": "2026-12-08_Client_Prop.html", "content": "<p>Hi</p>"})
    assert up["uploaded"] is True
    await http.aclose()


@pytest.mark.asyncio
async def test_xero_connector_stays_strictly_draft_only() -> None:
    posted_bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "identity.xero.com":
            return httpx.Response(200, json={"access_token": "xero-tok", "expires_in": 1800})
        assert req.headers["Xero-Tenant-Id"] == "tenant-1"
        if req.method == "POST":
            body = json.loads(req.content.decode("utf-8"))
            posted_bodies.append(body)
            return httpx.Response(200, json={"Invoices": [{"InvoiceID": "x-1", "Status": "DRAFT"}]})
        return httpx.Response(200, json={"Invoices": []})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    xero = XeroDraftConnector(
        config=XeroConfig(
            client_id="xcid", client_secret="xsec", refresh_token="xrt", tenant_id="tenant-1"
        ),
        client=http,
    )
    inv = await xero.create_draft_invoice(
        {"client_name": "Acme SG", "subtotal": 5000, "status": "AUTHORISED"}
    )
    assert inv["status"] == "draft"
    assert posted_bodies[0]["Invoices"][0]["Status"] == "DRAFT"

    exp = await xero.log_expense({"vendor": "Zoom", "amount_sgd": 25.0})
    assert exp["status"] == "draft"
    assert posted_bodies[1]["Invoices"][0]["Type"] == "ACCPAY"
    assert posted_bodies[1]["Invoices"][0]["Status"] == "DRAFT"
    await http.aclose()


@pytest.mark.asyncio
async def test_web_fetch_wired_to_ssrf_guard_and_https_claims() -> None:
    handlers = build_default_handlers()
    with pytest.raises(ValueError, match="https://"):
        await handlers["web.fetch_url"]({"url": "http://127.0.0.1/secret"})
    with pytest.raises(ValueError, match="non-public IP"):
        await handlers["web.fetch_url"]({"url": "https://127.0.0.1/secret"})

    claims = validate_sourced_claims(
        [
            {"claim": "Insecure", "source_url": "http://example.com"},
            {"claim": "Secure", "source_url": "https://mas.gov.sg/ai"},
        ]
    )
    assert len(claims) == 1
    assert claims[0]["source_url"] == "https://mas.gov.sg/ai"
