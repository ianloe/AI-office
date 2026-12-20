"""At-most-once executor for approved actions via mcp-gateway."""

from __future__ import annotations

import hmac
import json
import os
from contextlib import suppress
from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg

from services.approval_gateway.store import ApprovalStore
from services.mcp_gateway.tokens import (
    issue_agent_token,
    issue_approval_token,
    payload_sha256,
)
from ts_agent_core.actions import build_execution_arguments, resolve_action_spec
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.models import ApprovalStatus

SGT = ZoneInfo("Asia/Singapore")
EXECUTOR_AGENT_ID = "action_executor"


async def execute_approved_action(
    *,
    approval_id: str,
    store: ApprovalStore,
    audit: AuditLogger | InMemoryAuditLogger,
    mcp_gateway_url: str | None = None,
    mcp_http: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Claim and execute an approved action at most once.

    State transitions:
      approved -> executing -> executed          (HTTP 2xx, definitive success)
      approved -> executing -> execution_failed  (pre-call validation error or HTTP 4xx)
      approved -> executing -> outcome_unknown   (timeout, network error, or HTTP 5xx)

    Never retries an executing or outcome_unknown record.
    """
    existing = store.get(approval_id)
    if existing is None:
        return {"status": "not_found", "approval_id": approval_id}

    action_type = str(existing["action_type"])
    spec = resolve_action_spec(action_type)
    if spec is None or not spec.executable or not spec.mcp_tool:
        return {
            "status": existing["status"],
            "approval_id": approval_id,
            "executable": False,
        }

    exec_key = str(uuid4())
    claimed = store.claim_for_execution(
        approval_id, execution_key=exec_key, claimed_at=datetime.now(tz=SGT)
    )
    if claimed is None:
        latest = store.get(approval_id) or existing
        return {
            "status": latest["status"],
            "approval_id": approval_id,
            "skipped": True,
        }

    final_payload = claimed.get("final_payload")
    if final_payload is None:
        final_payload = (
            claimed["edited_payload"]
            if claimed.get("edited_payload") is not None
            else claimed["draft_payload"]
        )

    expected_hash = claimed.get("final_payload_hash") or payload_sha256(final_payload)
    actual_hash = payload_sha256(final_payload)
    if not hmac.compare_digest(str(expected_hash), actual_hash):
        err = "Approved payload hash mismatch; refusing to execute"
        store.update(
            approval_id,
            {"status": ApprovalStatus.EXECUTION_FAILED.value, "execution_error": err},
        )
        audit.record(
            trace_id=claimed["trace_id"],
            agent_id=EXECUTOR_AGENT_ID,
            event_type="outbound",
            action=action_type,
            payload={"approval_id": approval_id, "error": err},
            status="denied",
        )
        return {"status": ApprovalStatus.EXECUTION_FAILED.value, "error": err}

    try:
        mcp_tool, call_args = build_execution_arguments(action_type, final_payload)
    except ValueError as exc:
        err = str(exc)
        store.update(
            approval_id,
            {"status": ApprovalStatus.EXECUTION_FAILED.value, "execution_error": err},
        )
        audit.record(
            trace_id=claimed["trace_id"],
            agent_id=EXECUTOR_AGENT_ID,
            event_type="outbound",
            action=action_type,
            payload={"approval_id": approval_id, "error": err},
            status="failed",
        )
        return {"status": ApprovalStatus.EXECUTION_FAILED.value, "error": err}

    executor_bearer = issue_agent_token(EXECUTOR_AGENT_ID)
    url = (mcp_gateway_url or os.getenv("MCP_GATEWAY_URL") or "http://mcp-gateway:8001").rstrip(
        "/"
    )
    headers = {"Authorization": f"Bearer {executor_bearer}"}

    if spec.multi_recipient and mcp_tool == "email.send":
        return await _execute_multi_recipient_email(
            approval_id=approval_id,
            claimed=claimed,
            call_args=call_args,
            actual_hash=actual_hash,
            store=store,
            audit=audit,
            url=url,
            headers=headers,
            mcp_http=mcp_http,
        )

    approval_token = issue_approval_token(
        approval_id=approval_id,
        agent_id=EXECUTOR_AGENT_ID,
        requester_agent=str(claimed["agent_id"]),
        tool_name=mcp_tool,
        arguments=call_args,
    )
    req_body = {
        "agent_id": EXECUTOR_AGENT_ID,
        "trace_id": claimed["trace_id"],
        "tool_name": mcp_tool,
        "arguments": call_args,
        "approval_token": approval_token,
    }

    try:
        if mcp_http is not None:
            resp = await mcp_http.post("/tools/call", json=req_body, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(f"{url}/tools/call", json=req_body, headers=headers)
    except Exception as exc:
        err = f"Unknown outcome after dispatch ({type(exc).__name__}): {exc}"
        store.update(
            approval_id,
            {"status": ApprovalStatus.OUTCOME_UNKNOWN.value, "execution_error": err},
        )
        audit.record(
            trace_id=claimed["trace_id"],
            agent_id=EXECUTOR_AGENT_ID,
            event_type="outbound",
            action=mcp_tool,
            payload={
                "approval_id": approval_id,
                "requester_agent": claimed["agent_id"],
                "execution_key": exec_key,
                "error": err,
            },
            status="outcome_unknown",
        )
        return {"status": ApprovalStatus.OUTCOME_UNKNOWN.value, "error": err}

    if 200 <= resp.status_code < 300:
        body: dict[str, Any] = resp.json()
        now = datetime.now(tz=SGT)
        store.update(
            approval_id,
            {
                "status": ApprovalStatus.EXECUTED.value,
                "executed_at": now.isoformat(),
                "execution_result": body.get("result", {}),
                "execution_error": None,
            },
        )
        audit.record(
            trace_id=claimed["trace_id"],
            agent_id=EXECUTOR_AGENT_ID,
            event_type="outbound",
            action=mcp_tool,
            payload={
                "approval_id": approval_id,
                "requester_agent": claimed["agent_id"],
                "execution_key": exec_key,
                "arguments_sha256": actual_hash,
            },
            status="ok",
        )
        return {
            "status": ApprovalStatus.EXECUTED.value,
            "approval_id": approval_id,
            "mcp_tool": mcp_tool,
            "result": body.get("result", {}),
        }

    if 400 <= resp.status_code < 500:
        err = f"mcp-gateway rejected ({resp.status_code}): {resp.text[:300]}"
        store.update(
            approval_id,
            {"status": ApprovalStatus.EXECUTION_FAILED.value, "execution_error": err},
        )
        audit.record(
            trace_id=claimed["trace_id"],
            agent_id=EXECUTOR_AGENT_ID,
            event_type="outbound",
            action=mcp_tool,
            payload={
                "approval_id": approval_id,
                "requester_agent": claimed["agent_id"],
                "status_code": resp.status_code,
            },
            status="denied",
        )
        return {"status": ApprovalStatus.EXECUTION_FAILED.value, "error": err}

    err = f"Unknown outcome (HTTP {resp.status_code}): {resp.text[:300]}"
    store.update(
        approval_id,
        {"status": ApprovalStatus.OUTCOME_UNKNOWN.value, "execution_error": err},
    )
    audit.record(
        trace_id=claimed["trace_id"],
        agent_id=EXECUTOR_AGENT_ID,
        event_type="outbound",
        action=mcp_tool,
        payload={
            "approval_id": approval_id,
            "requester_agent": claimed["agent_id"],
            "execution_key": exec_key,
            "status_code": resp.status_code,
        },
        status="outcome_unknown",
    )
    return {"status": ApprovalStatus.OUTCOME_UNKNOWN.value, "error": err}


def _record_child_execution(
    *,
    approval_id: str,
    recipient: str,
    execution_key: str,
    status: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        return
    with suppress(Exception), psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO approval_executions (
                approval_id, recipient, execution_key, status, result, error
            )
            VALUES (%s, %s, %s, %s, %s::jsonb, %s)
            """,
            (
                approval_id,
                recipient,
                execution_key,
                status,
                json.dumps(result, default=str) if result is not None else None,
                error,
            ),
        )
        conn.commit()


async def _execute_multi_recipient_email(
    *,
    approval_id: str,
    claimed: dict[str, Any],
    call_args: dict[str, Any],
    actual_hash: str,
    store: ApprovalStore,
    audit: AuditLogger | InMemoryAuditLogger,
    url: str,
    headers: dict[str, str],
    mcp_http: httpx.AsyncClient | None,
) -> dict[str, Any]:
    """Fan out a multi-recipient email approval into single-recipient email.send calls."""
    raw_recipients = call_args.get("recipients")
    if not isinstance(raw_recipients, list):
        recipients = [str(call_args.get("to", "")).strip()] if call_args.get("to") else []
    else:
        recipients = [str(r).strip() for r in raw_recipients if str(r).strip()]

    if not recipients:
        err = "No recipients specified for multi-recipient email action"
        store.update(
            approval_id,
            {"status": ApprovalStatus.EXECUTION_FAILED.value, "execution_error": err},
        )
        return {"status": ApprovalStatus.EXECUTION_FAILED.value, "error": err}

    subject = str(call_args.get("subject") or call_args.get("course_title") or "Tactics Solutions")
    body = str(call_args.get("body", ""))
    outcomes: list[dict[str, Any]] = []
    any_unknown = False
    any_failed = False

    for to_addr in recipients:
        child_key = str(uuid4())
        single_args = {"to": to_addr, "subject": subject, "body": body}
        tok = issue_approval_token(
            approval_id=approval_id,
            agent_id=EXECUTOR_AGENT_ID,
            requester_agent=str(claimed["agent_id"]),
            tool_name="email.send",
            arguments=single_args,
        )
        req_body = {
            "agent_id": EXECUTOR_AGENT_ID,
            "trace_id": claimed["trace_id"],
            "tool_name": "email.send",
            "arguments": single_args,
            "approval_token": tok,
        }
        try:
            if mcp_http is not None:
                resp = await mcp_http.post("/tools/call", json=req_body, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.post(f"{url}/tools/call", json=req_body, headers=headers)
        except Exception as exc:
            any_unknown = True
            err = f"{type(exc).__name__}: {exc}"
            _record_child_execution(
                approval_id=approval_id,
                recipient=to_addr,
                execution_key=child_key,
                status=ApprovalStatus.OUTCOME_UNKNOWN.value,
                error=err,
            )
            audit.record(
                trace_id=claimed["trace_id"],
                agent_id=EXECUTOR_AGENT_ID,
                event_type="outbound",
                action="email.send",
                payload={"approval_id": approval_id, "to": to_addr, "error": err},
                status="outcome_unknown",
            )
            outcomes.append({"to": to_addr, "status": ApprovalStatus.OUTCOME_UNKNOWN.value})
            continue

        if 200 <= resp.status_code < 300:
            res_data = resp.json().get("result", {})
            _record_child_execution(
                approval_id=approval_id,
                recipient=to_addr,
                execution_key=child_key,
                status=ApprovalStatus.EXECUTED.value,
                result=res_data,
            )
            audit.record(
                trace_id=claimed["trace_id"],
                agent_id=EXECUTOR_AGENT_ID,
                event_type="outbound",
                action="email.send",
                payload={
                    "approval_id": approval_id,
                    "to": to_addr,
                    "execution_key": child_key,
                    "arguments_sha256": actual_hash,
                },
                status="ok",
            )
            outcomes.append({"to": to_addr, "status": ApprovalStatus.EXECUTED.value})
        elif 400 <= resp.status_code < 500:
            any_failed = True
            err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            _record_child_execution(
                approval_id=approval_id,
                recipient=to_addr,
                execution_key=child_key,
                status=ApprovalStatus.EXECUTION_FAILED.value,
                error=err,
            )
            outcomes.append(
                {"to": to_addr, "status": ApprovalStatus.EXECUTION_FAILED.value, "error": err}
            )
        else:
            any_unknown = True
            err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            _record_child_execution(
                approval_id=approval_id,
                recipient=to_addr,
                execution_key=child_key,
                status=ApprovalStatus.OUTCOME_UNKNOWN.value,
                error=err,
            )
            outcomes.append(
                {"to": to_addr, "status": ApprovalStatus.OUTCOME_UNKNOWN.value, "error": err}
            )

    final_status = (
        ApprovalStatus.OUTCOME_UNKNOWN.value
        if any_unknown
        else (
            ApprovalStatus.EXECUTION_FAILED.value
            if any_failed
            else ApprovalStatus.EXECUTED.value
        )
    )
    store.update(
        approval_id,
        {
            "status": final_status,
            "executed_at": datetime.now(tz=SGT).isoformat()
            if final_status == ApprovalStatus.EXECUTED.value
            else None,
            "execution_result": {"recipients": outcomes},
            "execution_error": None
            if final_status == ApprovalStatus.EXECUTED.value
            else "One or more recipients failed or had unknown outcome",
        },
    )
    return {
        "status": final_status,
        "approval_id": approval_id,
        "mcp_tool": "email.send",
        "result": {"recipients": outcomes},
    }
