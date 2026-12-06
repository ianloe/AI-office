"""MCP Gateway: single credentialed boundary with per-agent least-privilege scopes."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.email_imap_smtp import ImapSmtpEmailConnector
from services.mcp_gateway.tokens import (
    ConsumedTokenStore,
    InMemoryConsumedTokenStore,
    verify_agent_token,
    verify_approval_token,
)
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.config import Settings, get_settings
from ts_agent_core.http_hardening import apply_fastapi_hardening
from ts_agent_core.logging import configure_logging, get_logger
from ts_agent_core.models import ToolCallRequest, ToolCallResponse

configure_logging("mcp-gateway")
log = get_logger("mcp-gateway")

ToolHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

_EMAIL_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_MAX_EMAIL_BODY_CHARS = 20_000
_MAX_EMAILS_PER_HOUR = 20


def validate_email_send_args(args: dict[str, Any]) -> None:
    """Validate single recipient, block header injection/CC/BCC, and cap body size (H4)."""
    if args.get("cc") or args.get("bcc"):
        raise HTTPException(status_code=400, detail="CC and BCC fields are prohibited")
    to_raw = str(args.get("to", "")).strip()
    if any(ch in to_raw for ch in ("\r", "\n", ",", ";")):
        raise HTTPException(status_code=400, detail="Invalid or multiple recipients rejected")
    if not _EMAIL_ADDR_RE.match(to_raw):
        raise HTTPException(status_code=400, detail="Recipient must be a single valid email")
    subject = str(args.get("subject", ""))
    if any(ch in subject for ch in ("\r", "\n")):
        raise HTTPException(status_code=400, detail="Header injection in subject rejected")
    body = str(args.get("body", ""))
    if len(body) > _MAX_EMAIL_BODY_CHARS:
        raise HTTPException(status_code=400, detail="Email body exceeds maximum allowed length")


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
    consumed_store: ConsumedTokenStore | None = None,
) -> FastAPI:
    """Create the MCP Gateway FastAPI application."""
    cfg = settings or get_settings()
    if audit_logger is not None:
        audit: AuditLogger | InMemoryAuditLogger = audit_logger
    elif os.getenv("DATABASE_URL"):
        audit = AuditLogger(os.environ["DATABASE_URL"])
    else:
        audit = InMemoryAuditLogger()
    tool_handlers = handlers or build_default_handlers()
    jti_store: ConsumedTokenStore = consumed_store or InMemoryConsumedTokenStore()
    send_timestamps: dict[str, list[float]] = {}

    is_prod = os.getenv("TS_ENV", "development").lower() == "production"
    application = FastAPI(
        title="TS-Office MCP Gateway",
        version="0.1.0",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    apply_fastapi_hardening(application)

    @application.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "mcp-gateway"}

    @application.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @application.post("/tools/call", response_model=ToolCallResponse)
    async def call_tool(
        req: ToolCallRequest,
        authorization: str | None = Header(default=None),
    ) -> ToolCallResponse:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer agent credential")
        token = authorization.removeprefix("Bearer ").strip()
        auth_agent_id = verify_agent_token(token)
        if not auth_agent_id:
            audit.record(
                trace_id=req.trace_id,
                agent_id=req.agent_id,
                event_type="tool_call",
                action=req.tool_name,
                payload={"reason": "invalid_agent_token"},
                status="denied",
            )
            raise HTTPException(status_code=401, detail="Invalid agent credential")

        if req.agent_id and req.agent_id != auth_agent_id:
            audit.record(
                trace_id=req.trace_id,
                agent_id=auth_agent_id,
                event_type="tool_call",
                action=req.tool_name,
                payload={"reason": "agent_impersonation_attempt", "claimed": req.agent_id},
                status="denied",
            )
            raise HTTPException(status_code=403, detail="Agent identity mismatch")

        if not cfg.is_tool_allowed(auth_agent_id, req.tool_name):
            audit.record(
                trace_id=req.trace_id,
                agent_id=auth_agent_id,
                event_type="tool_call",
                action=req.tool_name,
                payload={"reason": "scope_denied"},
                status="denied",
            )
            raise HTTPException(
                status_code=403,
                detail=f"Agent '{auth_agent_id}' is not permitted to call '{req.tool_name}'",
            )

        if cfg.tool_requires_approval(req.tool_name):
            if not req.approval_token:
                audit.record(
                    trace_id=req.trace_id,
                    agent_id=auth_agent_id,
                    event_type="tool_call",
                    action=req.tool_name,
                    payload={"reason": "missing_approval_token"},
                    status="denied",
                )
                raise HTTPException(
                    status_code=403,
                    detail=f"Tool '{req.tool_name}' requires a valid approval_token",
                )
            ok, reason = verify_approval_token(
                req.approval_token,
                agent_id=auth_agent_id,
                tool_name=req.tool_name,
                arguments=req.arguments,
                consumed_store=jti_store,
            )
            if not ok:
                audit.record(
                    trace_id=req.trace_id,
                    agent_id=auth_agent_id,
                    event_type="tool_call",
                    action=req.tool_name,
                    payload={"reason": f"invalid_approval_token:{reason}"},
                    status="denied",
                )
                raise HTTPException(status_code=403, detail=f"Invalid approval_token: {reason}")

        handler = tool_handlers.get(req.tool_name)
        if handler is None:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {req.tool_name}")

        if req.tool_name == "email.send":
            validate_email_send_args(req.arguments)
            now_ts = time.time()
            recent = [t for t in send_timestamps.get(auth_agent_id, []) if now_ts - t < 3600]
            if len(recent) >= _MAX_EMAILS_PER_HOUR:
                raise HTTPException(status_code=429, detail="Hourly email send rate cap reached")
            recent.append(now_ts)
            send_timestamps[auth_agent_id] = recent

        result = await handler(req.arguments)
        audit.record(
            trace_id=req.trace_id,
            agent_id=auth_agent_id,
            event_type="tool_call",
            action=req.tool_name,
            payload={"ok": True},
            status="ok",
        )
        return ToolCallResponse(ok=True, tool_name=req.tool_name, result=result)

    return application


app = create_app()
