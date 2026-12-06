"""Approval Gateway: L0/L1 human-in-the-loop approval queue, expiry, and Telegram notifications."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.mcp_gateway.tokens import issue_approval_token, payload_sha256
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.logging import configure_logging, get_logger
from ts_agent_core.models import (
    ApprovalCreateRequest,
    ApprovalDecision,
    ApprovalStatus,
)

SGT = ZoneInfo("Asia/Singapore")
configure_logging("approval-gateway")
log = get_logger("approval-gateway")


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
) -> FastAPI:
    """Create Approval Gateway FastAPI application."""
    audit = audit_logger or InMemoryAuditLogger()
    store: dict[str, dict[str, Any]] = {}

    application = FastAPI(title="TS-Office Approval Gateway", version="0.1.0")

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "approval-gateway"}

    @application.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @application.post("/approvals")
    async def create_approval(req: ApprovalCreateRequest) -> dict[str, Any]:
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
            "approval_token": None,
            "expires_at": expires_at.isoformat(),
            "created_at": now.isoformat(),
            "resolved_at": None,
        }
        store[approval_id] = record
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
    async def list_approvals(status: str | None = None) -> dict[str, Any]:
        items = list(store.values())
        if status:
            items = [item for item in items if item["status"] == status]
        return {"approvals": items, "count": len(items)}

    @application.get("/approvals/{approval_id}")
    async def get_approval(approval_id: str) -> dict[str, Any]:
        record = store.get(approval_id)
        if not record:
            raise HTTPException(status_code=404, detail="Approval not found")
        return record

    @application.post("/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, body: ApprovalDecision) -> dict[str, Any]:
        record = store.get(approval_id)
        if not record:
            raise HTTPException(status_code=404, detail="Approval not found")
        if record["status"] != ApprovalStatus.PENDING.value:
            raise HTTPException(status_code=409, detail=f"Approval already {record['status']}")

        now = datetime.now(tz=SGT)
        if now > datetime.fromisoformat(record["expires_at"]):
            record["status"] = ApprovalStatus.EXPIRED.value
            raise HTTPException(status_code=410, detail="Approval has expired")

        if body.decision not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
            raise HTTPException(status_code=400, detail="Decision must be approved or rejected")

        final_payload = body.edited_payload or record["draft_payload"]
        record["edited_payload"] = body.edited_payload
        record["status"] = body.decision.value
        record["reviewer"] = body.reviewer
        record["review_note"] = body.review_note
        record["resolved_at"] = now.isoformat()

        if body.decision == ApprovalStatus.APPROVED:
            record["approval_token"] = issue_approval_token(
                approval_id=approval_id,
                agent_id=record["agent_id"],
                action_type=record["action_type"],
                payload=final_payload,
            )

        audit.record(
            trace_id=record["trace_id"],
            agent_id=record["agent_id"],
            event_type="approval",
            action=f"decision_{body.decision.value}",
            payload={
                "approval_id": approval_id,
                "reviewer": body.reviewer,
                "edited": body.edited_payload is not None,
            },
        )
        return record

    @application.post("/approvals/expire")
    async def expire_stale() -> dict[str, int]:
        now = datetime.now(tz=SGT)
        expired_count = 0
        for record in store.values():
            if (
                record["status"] == ApprovalStatus.PENDING.value
                and now > datetime.fromisoformat(record["expires_at"])
            ):
                record["status"] = ApprovalStatus.EXPIRED.value
                expired_count += 1
        return {"expired": expired_count}

    return application


app = create_app()
