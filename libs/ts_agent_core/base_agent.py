"""Base agent runtime combining bus, budgets, audit logging, LLM, and MCP tool calls."""

from __future__ import annotations

import asyncio
import os
from abc import ABC, abstractmethod
from typing import Any

import httpx

from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.budgets import BudgetAndControlGuard
from ts_agent_core.config import Settings
from ts_agent_core.llm import LLMClient, LLMResponse
from ts_agent_core.logging import AGENT_REQUESTS, get_logger
from ts_agent_core.models import (
    ApprovalCreateRequest,
    AutonomyLevel,
    TaskMessage,
    ToolCallRequest,
    ToolCallResponse,
)


class BaseAgent(ABC):
    """Base class for all 11 TS-Office agents."""

    agent_id: str
    system_prompt: str

    def __init__(
        self,
        *,
        agent_id: str,
        system_prompt: str,
        settings: Settings,
        llm_client: LLMClient,
        audit_logger: AuditLogger | InMemoryAuditLogger,
        guard: BudgetAndControlGuard | None = None,
        mcp_http: httpx.AsyncClient | None = None,
        approval_http: httpx.AsyncClient | None = None,
        mcp_agent_token: str | None = None,
        approval_create_token: str | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.system_prompt = system_prompt
        self.settings = settings
        self.llm = llm_client
        self.audit = audit_logger
        self.guard = guard
        self._mcp_http = mcp_http
        self._approval_http = approval_http
        self._mcp_agent_token = mcp_agent_token or os.getenv("MCP_AGENT_TOKEN", "")
        self._approval_create_token = approval_create_token or os.getenv(
            "APPROVAL_CREATE_TOKEN", ""
        )
        self.log = get_logger(f"agent.{agent_id}", agent_id=agent_id)

    def _persist_usage_row(self, resp: LLMResponse) -> None:
        """Best-effort insert into Postgres agent_usage table when DATABASE_URL is set."""
        db_url = os.getenv("DATABASE_URL")
        if not db_url:
            return
        try:
            import psycopg

            with psycopg.connect(db_url) as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_usage (
                        agent_id, provider, model, input_tokens, output_tokens, cost_sgd
                    )
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.agent_id,
                        resp.provider,
                        resp.model,
                        resp.input_tokens,
                        resp.output_tokens,
                        resp.cost_sgd,
                    ),
                )
                conn.commit()
        except Exception as exc:
            self.log.warning("persist_usage_failed", error=str(exc))

    async def call_llm(
        self,
        *,
        trace_id: str,
        user_prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """Check pause/budget guards, call LLM with retries, and write audit events."""
        if self.guard is not None:
            self.guard.assert_active()
            self.guard.assert_within_budget()

        self.audit.record(
            trace_id=trace_id,
            agent_id=self.agent_id,
            event_type="prompt",
            action="llm_complete",
            payload={"prompt_preview": user_prompt[:500]},
        )

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                resp = await self.llm.complete(
                    system_prompt=self.system_prompt,
                    user_prompt=user_prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                if self.guard is not None:
                    self.guard.record_usage(
                        resp.input_tokens + resp.output_tokens,
                        resp.cost_sgd,
                    )
                self._persist_usage_row(resp)
                self.audit.record(
                    trace_id=trace_id,
                    agent_id=self.agent_id,
                    event_type="llm_response",
                    action="llm_complete",
                    payload={
                        "provider": resp.provider,
                        "model": resp.model,
                        "input_tokens": resp.input_tokens,
                        "output_tokens": resp.output_tokens,
                        "cost_sgd": resp.cost_sgd,
                    },
                )
                return resp
            except Exception as exc:
                last_exc = exc
                await asyncio.sleep(0.5 * (2**attempt))

        self.audit.record(
            trace_id=trace_id,
            agent_id=self.agent_id,
            event_type="llm_response",
            action="llm_complete",
            payload={"error": str(last_exc)},
            status="error",
        )
        if last_exc is None:
            raise RuntimeError("LLM completion failed without an exception")
        raise last_exc

    async def call_tool(
        self,
        *,
        trace_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        approval_token: str | None = None,
    ) -> ToolCallResponse:
        """Invoke a scoped tool through mcp-gateway."""
        req = ToolCallRequest(
            agent_id=self.agent_id,
            trace_id=trace_id,
            tool_name=tool_name,
            arguments=arguments,
            approval_token=approval_token,
        )
        headers = (
            {"Authorization": f"Bearer {self._mcp_agent_token}"}
            if self._mcp_agent_token
            else {}
        )
        if self._mcp_http is not None:
            resp = await self._mcp_http.post("/tools/call", json=req.model_dump(), headers=headers)
            resp.raise_for_status()
            return ToolCallResponse.model_validate(resp.json())
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self.settings.mcp_gateway_url}/tools/call",
                json=req.model_dump(),
                headers=headers,
            )
            resp.raise_for_status()
            return ToolCallResponse.model_validate(resp.json())

    async def request_approval(
        self,
        *,
        task_id: Any,
        trace_id: str,
        action_type: str,
        summary: str,
        draft_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Submit an L0/L1 draft to the approval-gateway."""
        level_str = self.settings.get_autonomy_level(self.agent_id, action_type)
        req = ApprovalCreateRequest(
            task_id=task_id,
            trace_id=trace_id,
            agent_id=self.agent_id,
            action_type=action_type,
            autonomy_level=AutonomyLevel(level_str),
            summary=summary,
            draft_payload=draft_payload,
        )
        headers = (
            {"Authorization": f"Bearer {self._approval_create_token}"}
            if self._approval_create_token
            else {}
        )
        if self._approval_http is not None:
            resp = await self._approval_http.post(
                "/approvals", json=req.model_dump(mode="json"), headers=headers
            )
            resp.raise_for_status()
            result: dict[str, Any] = resp.json()
            return result
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{self.settings.approval_gateway_url}/approvals",
                json=req.model_dump(mode="json"),
                headers=headers,
            )
            resp.raise_for_status()
            result_ext: dict[str, Any] = resp.json()
            return result_ext

    async def run_task(self, task: TaskMessage) -> dict[str, Any]:
        """Execute a task with guard checks, metrics, and audit logging."""
        if self.guard is not None:
            self.guard.assert_active()
        try:
            result = await self.handle_task(task)
            AGENT_REQUESTS.labels(
                agent_id=self.agent_id,
                task_type=task.task_type,
                status="completed",
            ).inc()
            return result
        except Exception as exc:
            AGENT_REQUESTS.labels(
                agent_id=self.agent_id,
                task_type=task.task_type,
                status="failed",
            ).inc()
            self.audit.record(
                trace_id=task.trace_id,
                agent_id=self.agent_id,
                event_type="decision",
                action=task.task_type,
                payload={"error": str(exc)},
                status="error",
            )
            raise

    @abstractmethod
    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        """Agent-specific task handler."""
