"""Pydantic v2 domain models shared across TS-Office services and agents."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

SGT = ZoneInfo("Asia/Singapore")


def now_sgt() -> datetime:
    """Return current timezone-aware datetime in Asia/Singapore."""
    return datetime.now(tz=SGT)


class AutonomyLevel(StrEnum):
    L0 = "L0"  # Draft only
    L1 = "L1"  # Act after human approval
    L2 = "L2"  # Act then notify
    L3 = "L3"  # Fully autonomous


class TaskStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EXECUTING = "executing"
    EXECUTED = "executed"
    EXECUTION_FAILED = "execution_failed"
    OUTCOME_UNKNOWN = "outcome_unknown"
    REJECTED = "rejected"
    EXPIRED = "expired"


class TaskMessage(BaseModel):
    """Message routed between agents via Redis Streams."""

    task_id: UUID = Field(default_factory=uuid4)
    trace_id: str = Field(default_factory=lambda: uuid4().hex)
    parent_task_id: UUID | None = None
    source_agent: str
    target_agent: str
    task_type: str
    priority: int = 5
    hop_count: int = 0
    payload: dict[str, Any] = Field(default_factory=dict)
    signature: str = ""
    created_at: datetime = Field(default_factory=now_sgt)


class ApprovalCreateRequest(BaseModel):
    """Payload submitted by an agent to request Ian's approval."""

    task_id: UUID | None = None
    trace_id: str
    agent_id: str
    action_type: str
    autonomy_level: AutonomyLevel = AutonomyLevel.L1
    summary: str
    draft_payload: dict[str, Any]
    expires_in_hours: int = 24


class ApprovalDecision(BaseModel):
    """Human decision submitted from Dashboard or Telegram."""

    decision: ApprovalStatus
    reviewer: str = "Ian Loe"
    review_note: str | None = None
    edited_payload: dict[str, Any] | None = None


class ToolCallRequest(BaseModel):
    """Scoped tool invocation sent by an agent to mcp-gateway."""

    agent_id: str
    trace_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    approval_token: str | None = None


class ToolCallResponse(BaseModel):
    """Standardised response from mcp-gateway."""

    ok: bool
    tool_name: str
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class QuarantinedInput(BaseModel):
    """Result of sanitising and scanning untrusted external content."""

    clean_text: str
    wrapped_text: str
    injection_detected: bool
    matched_patterns: list[str] = Field(default_factory=list)
    pii_redacted: list[str] = Field(default_factory=list)
