"""Approval Gateway: authenticated L0/L1 queue, Postgres persistence, and Telegram webhook."""

from __future__ import annotations

import asyncio
import hmac
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.approval_gateway.store import (
    ApprovalStore,
    InMemoryApprovalStore,
    PostgresApprovalStore,
)
from services.mcp_gateway.tokens import issue_approval_token, payload_sha256
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.http_hardening import apply_fastapi_hardening
from ts_agent_core.logging import configure_logging, get_logger
from ts_agent_core.models import (
    ApprovalCreateRequest,
    ApprovalDecision,
    ApprovalStatus,
)
from ts_agent_core.secrets import require_secret

SGT = ZoneInfo("Asia/Singapore")
configure_logging("approval-gateway")
log = get_logger("approval-gateway")


def _verify_bearer(authorization: str | None, secret_env_name: str) -> None:
    expected = require_secret(secret_env_name, min_length=32)
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer credential")
    supplied = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="Invalid credential")


async def _notify_telegram(approval: dict[str, Any]) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "")
    if not token or not chat_id:
        return
    text = (
        f"[TS-Office Approval Required]\n"
        f"Agent: {approval['agent_id']}\n"
        f"Action: {approval['action_type']} ({approval['autonomy_level']})\n"
        f"Summary: {approval['summary']}\n"
        f"ID: {approval['approval_id']}"
    )
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": text,
                    "reply_markup": {
                        "inline_keyboard": [
                            [
                                {
                                    "text": "Approve",
                                    "callback_data": f"approve:{approval['approval_id']}",
                                },
                                {
                                    "text": "Reject",
                                    "callback_data": f"reject:{approval['approval_id']}",
                                },
                            ]
                        ]
                    },
                },
            )
    except Exception as exc:
        log.warning("telegram_notify_failed", error=str(exc))


def create_app(
    audit_logger: AuditLogger | InMemoryAuditLogger | None = None,
    store: ApprovalStore | None = None,
    *,
    start_expiry_loop: bool = False,
) -> FastAPI:
    """Create authenticated Approval Gateway FastAPI application."""
    if audit_logger is not None:
        audit: AuditLogger | InMemoryAuditLogger = audit_logger
    elif os.getenv("DATABASE_URL"):
        audit = AuditLogger(os.environ["DATABASE_URL"])
    else:
        audit = InMemoryAuditLogger()

    if store is not None:
        approval_store: ApprovalStore = store
    elif os.getenv("DATABASE_URL"):
        approval_store = PostgresApprovalStore(os.environ["DATABASE_URL"])
    else:
        approval_store = InMemoryApprovalStore()

    async def _expiry_worker() -> None:
        while True:
            await asyncio.sleep(60.0)
            with suppress(Exception):
                approval_store.expire_stale(datetime.now(tz=SGT))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        task: asyncio.Task[None] | None = None
        if start_expiry_loop:
            task = asyncio.create_task(_expiry_worker())
        yield
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    is_prod = os.getenv("TS_ENV", "development").lower() == "production"
    application = FastAPI(
        title="TS-Office Approval Gateway",
        version="0.1.0",
        lifespan=lifespan,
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

    def _apply_decision(
        *,
        approval_id: str,
        decision: ApprovalStatus,
        server_reviewer: str,
        review_note: str | None = None,
        edited_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = approval_store.get(approval_id)
        if not record:
            raise HTTPException(status_code=404, detail="Approval not found")
        if record["status"] != ApprovalStatus.PENDING.value:
            raise HTTPException(status_code=409, detail=f"Approval already {record['status']}")

        now = datetime.now(tz=SGT)
        if now > datetime.fromisoformat(str(record["expires_at"])):
            approval_store.update(approval_id, {"status": ApprovalStatus.EXPIRED.value})
            raise HTTPException(status_code=410, detail="Approval has expired")

        if decision not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
            raise HTTPException(status_code=400, detail="Decision must be approved or rejected")

        final_payload = edited_payload or record["draft_payload"]
        updates: dict[str, Any] = {
            "edited_payload": edited_payload,
            "status": decision.value,
            "reviewer": server_reviewer,
            "review_note": review_note,
            "resolved_at": now.isoformat(),
        }
        approval_store.update(approval_id, updates)
        record.update(updates)

        if decision == ApprovalStatus.APPROVED:
            record["approval_token"] = issue_approval_token(
                approval_id=approval_id,
                agent_id=record["agent_id"],
                tool_name=record["action_type"],
                arguments=final_payload,
            )

        audit.record(
            trace_id=record["trace_id"],
            agent_id=record["agent_id"],
            event_type="approval",
            action=f"decision_{decision.value}",
            payload={
                "approval_id": approval_id,
                "reviewer": server_reviewer,
                "edited": edited_payload is not None,
            },
        )
        return record

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "approval-gateway"}

    @application.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @application.post("/approvals")
    async def create_approval(
        req: ApprovalCreateRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_bearer(authorization, "APPROVAL_CREATE_TOKEN")
        approval_id = str(uuid4())
        now = datetime.now(tz=SGT)
        expires_at = now + timedelta(hours=req.expires_in_hours)
        record: dict[str, Any] = {
            "approval_id": approval_id,
            "task_id": str(req.task_id) if req.task_id else None,
            "trace_id": req.trace_id,
            "agent_id": req.agent_id,
            "action_type": req.action_type,
            "autonomy_level": req.autonomy_level.value,
            "summary": req.summary,
            "draft_payload": req.draft_payload,
            "edited_payload": None,
            "payload_hash": payload_sha256(req.draft_payload),
            "status": ApprovalStatus.PENDING.value,
            "reviewer": None,
            "review_note": None,
            "approval_token": None,  # nosec B105
            "expires_at": expires_at.isoformat(),
            "created_at": now.isoformat(),
            "resolved_at": None,
        }
        approval_store.create(record)
        audit.record(
            trace_id=req.trace_id,
            agent_id=req.agent_id,
            event_type="approval",
            action="create_approval",
            payload={"approval_id": approval_id, "action_type": req.action_type},
        )
        await _notify_telegram(record)
        return record

    @application.get("/approvals")
    async def list_approvals(
        status: str | None = None,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_bearer(authorization, "APPROVAL_REVIEWER_TOKEN")
        items = approval_store.list(status=status)
        return {"approvals": items, "count": len(items)}

    @application.get("/approvals/{approval_id}")
    async def get_approval(
        approval_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_bearer(authorization, "APPROVAL_REVIEWER_TOKEN")
        record = approval_store.get(approval_id)
        if not record:
            raise HTTPException(status_code=404, detail="Approval not found")
        return record

    @application.post("/approvals/{approval_id}/decide")
    async def decide_approval(
        approval_id: str,
        body: ApprovalDecision,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_bearer(authorization, "APPROVAL_REVIEWER_TOKEN")
        # Server-derived reviewer identity; body.reviewer is intentionally ignored.
        return _apply_decision(
            approval_id=approval_id,
            decision=body.decision,
            server_reviewer="Ian Loe (Dashboard)",
            review_note=body.review_note,
            edited_payload=body.edited_payload,
        )

    @application.post("/approvals/expire")
    async def expire_stale(
        authorization: str | None = Header(default=None),
    ) -> dict[str, int]:
        _verify_bearer(authorization, "APPROVAL_REVIEWER_TOKEN")
        return {"expired": approval_store.expire_stale(datetime.now(tz=SGT))}

    @application.post("/telegram/webhook")
    async def telegram_webhook(
        update: dict[str, Any],
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        expected_secret = require_secret("TELEGRAM_WEBHOOK_SECRET", min_length=32)
        if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            x_telegram_bot_api_secret_token, expected_secret
        ):
            raise HTTPException(status_code=401, detail="Invalid Telegram webhook secret")

        allowed_chat_id = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
        if not allowed_chat_id:
            raise HTTPException(status_code=403, detail="TELEGRAM_ALLOWED_CHAT_ID not configured")

        cb = update.get("callback_query")
        if not isinstance(cb, dict):
            return {"ok": True, "ignored": True}

        from_id = str(cb.get("from", {}).get("id", ""))
        chat_id = str(cb.get("message", {}).get("chat", {}).get("id", ""))
        if not (
            hmac.compare_digest(from_id, allowed_chat_id)
            and hmac.compare_digest(chat_id, allowed_chat_id)
        ):
            raise HTTPException(status_code=403, detail="Unauthorised Telegram chat or sender")

        data = str(cb.get("data", ""))
        if ":" not in data:
            raise HTTPException(status_code=400, detail="Malformed callback data")
        verb, approval_id = data.split(":", 1)
        if verb == "approve":
            decision = ApprovalStatus.APPROVED
        elif verb == "reject":
            decision = ApprovalStatus.REJECTED
        else:
            raise HTTPException(status_code=400, detail="Unsupported callback action")

        resolved = _apply_decision(
            approval_id=approval_id,
            decision=decision,
            server_reviewer="Ian Loe (Telegram)",
        )
        return {"ok": True, "status": resolved["status"], "approval_id": approval_id}

    return application


app = create_app()
