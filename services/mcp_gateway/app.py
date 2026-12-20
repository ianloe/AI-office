"""MCP Gateway: single credentialed boundary with per-agent least-privilege scopes."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import redis
from fastapi import FastAPI, Header, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.mcp_gateway.accounting_xero import XeroDraftConnector
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.email_imap_smtp import ImapSmtpEmailConnector
from services.mcp_gateway.espocrm import EspoCrmConnector
from services.mcp_gateway.google_connectors import (
    GoogleCalendarConnector,
    GoogleDriveConnector,
    GoogleOAuthConfig,
    GoogleOAuthTokenProvider,
)
from services.mcp_gateway.tokens import (
    ConsumedTokenStore,
    InMemoryConsumedTokenStore,
    RedisConsumedTokenStore,
    verify_agent_token,
    verify_approval_token,
)
from services.mcp_gateway.web_fetch import safe_fetch_url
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
    """Validate single recipient, block header injection/CC/BCC, allow-list, and size (H4)."""
    if args.get("cc") or args.get("bcc"):
        raise HTTPException(status_code=400, detail="CC and BCC fields are prohibited")
    to_raw = str(args.get("to", "")).strip()
    if any(ch in to_raw for ch in ("\r", "\n", ",", ";")):
        raise HTTPException(status_code=400, detail="Invalid or multiple recipients rejected")
    if not _EMAIL_ADDR_RE.match(to_raw):
        raise HTTPException(status_code=400, detail="Recipient must be a single valid email")
    allowlist_raw = os.getenv("EMAIL_ALLOWLIST", "").strip()
    if allowlist_raw:
        allowed = {addr.strip().lower() for addr in allowlist_raw.split(",") if addr.strip()}
        if to_raw.lower() not in allowed:
            raise HTTPException(
                status_code=403,
                detail=f"Recipient '{to_raw}' is not in EMAIL_ALLOWLIST",
            )
    subject = str(args.get("subject", ""))
    if any(ch in subject for ch in ("\r", "\n")):
        raise HTTPException(status_code=400, detail="Header injection in subject rejected")
    body = str(args.get("body", ""))
    if len(body) > _MAX_EMAIL_BODY_CHARS:
        raise HTTPException(status_code=400, detail="Email body exceeds maximum allowed length")


def _check_and_record_email_rate(
    agent_id: str,
    redis_client: redis.Redis[Any] | None,
    send_timestamps: dict[str, list[float]],
    max_per_hour: int = _MAX_EMAILS_PER_HOUR,
) -> bool:
    """Return True if under hourly cap and record send timestamp; False if rate-limited."""
    now_ts = time.time()
    window_start = now_ts - 3600.0
    if redis_client is not None:
        key = f"ts:email_rate:{agent_id}"
        member = f"{now_ts:.6f}-{os.urandom(4).hex()}"
        pipe = redis_client.pipeline()
        pipe.zremrangebyscore(key, 0, window_start)
        pipe.zcard(key)
        _, count = pipe.execute()
        if int(count) >= max_per_hour:
            return False
        pipe2 = redis_client.pipeline()
        pipe2.zadd(key, {member: now_ts})
        pipe2.expire(key, 3700)
        pipe2.execute()
        return True

    recent = [t for t in send_timestamps.get(agent_id, []) if t > window_start]
    if len(recent) >= max_per_hour:
        return False
    recent.append(now_ts)
    send_timestamps[agent_id] = recent
    return True


def build_default_handlers() -> dict[str, ToolHandler]:
    """Build default connector handlers, wiring live backends when enabled."""
    _, handlers = build_stateful_handlers(ConnectorState())

    # Gap #8: always wire SSRF-hardened web.fetch_url
    async def _web_fetch_url(args: dict[str, Any]) -> dict[str, Any]:
        return await safe_fetch_url(str(args.get("url", "")))

    handlers["web.fetch_url"] = _web_fetch_url

    if os.getenv("EMAIL_BACKEND", "mock").lower() == "imap_smtp":
        email_conn = ImapSmtpEmailConnector()
        handlers["email.list_unread"] = email_conn.list_unread
        handlers["email.read_message"] = email_conn.read_message
        handlers["email.send"] = email_conn.send

    if os.getenv("CRM_BACKEND", "mock").lower() == "espocrm":
        crm_conn = EspoCrmConnector()
        handlers["crm.search"] = crm_conn.search
        handlers["crm.upsert_record"] = crm_conn.upsert_record
        handlers["crm.log_note"] = crm_conn.log_note

    if os.getenv("GOOGLE_BACKEND", "mock").lower() == "google":
        g_cfg = GoogleOAuthConfig.from_env()
        g_tok = GoogleOAuthTokenProvider(g_cfg)
        cal_conn = GoogleCalendarConnector(g_tok, calendar_id=g_cfg.calendar_id)
        drv_conn = GoogleDriveConnector(g_tok, default_folder_id=g_cfg.drive_folder_id)
        handlers["calendar.list_events"] = cal_conn.list_events
        handlers["calendar.create_event"] = cal_conn.create_event
        handlers["drive.list_files"] = drv_conn.list_files
        handlers["drive.upload_file"] = drv_conn.upload_file

    if os.getenv("ACCOUNTING_BACKEND", "mock").lower() == "xero":
        xero_conn = XeroDraftConnector()
        handlers["accounting.list_invoices"] = xero_conn.list_invoices
        handlers["accounting.create_draft_invoice"] = xero_conn.create_draft_invoice
        handlers["accounting.log_expense"] = xero_conn.log_expense

    return handlers


def create_app(
    settings: Settings | None = None,
    audit_logger: AuditLogger | InMemoryAuditLogger | None = None,
    handlers: dict[str, ToolHandler] | None = None,
    consumed_store: ConsumedTokenStore | None = None,
    redis_client: redis.Redis[Any] | None = None,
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

    r_client: redis.Redis[Any] | None = redis_client
    if r_client is None and os.getenv("REDIS_URL"):
        r_client = redis.Redis.from_url(os.environ["REDIS_URL"])

    if consumed_store is not None:
        jti_store: ConsumedTokenStore = consumed_store
    elif r_client is not None:
        jti_store = RedisConsumedTokenStore(r_client)
    else:
        jti_store = InMemoryConsumedTokenStore()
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

        call_args = dict(req.arguments)
        if req.tool_name == "email.send":
            validate_email_send_args(call_args)
            if not _check_and_record_email_rate(auth_agent_id, r_client, send_timestamps):
                raise HTTPException(status_code=429, detail="Hourly email send rate cap reached")
        elif req.tool_name == "accounting.create_draft_invoice":
            # Safety invariant: accounting remains draft-only.
            call_args["status"] = "draft"

        result = await handler(call_args)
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
