"""MCP Gateway: single credentialed boundary with per-agent least-privilege scopes."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.email_imap_smtp import ImapSmtpEmailConnector
from services.mcp_gateway.tokens import verify_approval_token
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.config import Settings, get_settings
from ts_agent_core.logging import configure_logging, get_logger
from ts_agent_core.models import ToolCallRequest, ToolCallResponse

configure_logging("mcp-gateway")
log = get_logger("mcp-gateway")

ToolHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def build_default_handlers() -> dict[str, ToolHandler]:
    """Build default connector handlers, using IONOS IMAP/SMTP when enabled."""
    _, handlers = build_stateful_handlers(ConnectorState())
    if os.getenv("EMAIL_BACKEND", "mock").lower() == "imap_smtp":
        email_conn = ImapSmtpEmailConnector()
        handlers["email.list_unread"] = email_conn.list_unread
        handlers["email.read_message"] = email_conn.read_message
        handlers["email.send"] = email_conn.send
    return handlers


def create_app(
    settings: Settings | None = None,
    audit_logger: AuditLogger | InMemoryAuditLogger | None = None,
    handlers: dict[str, ToolHandler] | None = None,
) -> FastAPI:
    """Create the MCP Gateway FastAPI application."""
    cfg = settings or get_settings()
    audit = audit_logger or InMemoryAuditLogger()
    tool_handlers = handlers or build_default_handlers()

    application = FastAPI(title="TS-Office MCP Gateway", version="0.1.0")

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "mcp-gateway"}

    @application.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @application.post("/tools/call", response_model=ToolCallResponse)
    async def call_tool(req: ToolCallRequest) -> ToolCallResponse:
        if not cfg.is_tool_allowed(req.agent_id, req.tool_name):
            audit.record(
                trace_id=req.trace_id,
                agent_id=req.agent_id,
                event_type="tool_call",
                action=req.tool_name,
                payload={"reason": "scope_denied"},
                status="denied",
            )
            raise HTTPException(
                status_code=403,
                detail=f"Agent '{req.agent_id}' is not permitted to call '{req.tool_name}'",
            )

        if cfg.tool_requires_approval(req.tool_name):
            if not req.approval_token:
                audit.record(
                    trace_id=req.trace_id,
                    agent_id=req.agent_id,
                    event_type="tool_call",
                    action=req.tool_name,
                    payload={"reason": "missing_approval_token"},
                    status="denied",
                )
                raise HTTPException(
                    status_code=403,
                    detail=f"Tool '{req.tool_name}' requires a valid approval_token",
                )
            ok, reason = verify_approval_token(req.approval_token, agent_id=req.agent_id)
            if not ok:
                audit.record(
                    trace_id=req.trace_id,
                    agent_id=req.agent_id,
                    event_type="tool_call",
                    action=req.tool_name,
                    payload={"reason": f"invalid_approval_token:{reason}"},
                    status="denied",
                )
                raise HTTPException(status_code=403, detail=f"Invalid approval_token: {reason}")

        handler = tool_handlers.get(req.tool_name)
        if handler is None:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {req.tool_name}")

        result = await handler(req.arguments)
        audit.record(
            trace_id=req.trace_id,
            agent_id=req.agent_id,
            event_type="tool_call",
            action=req.tool_name,
            payload={"arguments": req.arguments, "ok": True},
            status="ok",
        )
        return ToolCallResponse(ok=True, tool_name=req.tool_name, result=result)

    return application


app = create_app()
