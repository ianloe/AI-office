"""Approval persistence stores (PostgreSQL for production, in-memory for tests)."""

from __future__ import annotations

import builtins
import json
import threading
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import psycopg

from ts_agent_core.models import ApprovalStatus

SGT = ZoneInfo("Asia/Singapore")


class ApprovalStore(Protocol):
    """Persistence interface for L0/L1 approval records and at-most-once execution."""

    def create(self, record: dict[str, Any]) -> None: ...

    def get(self, approval_id: str) -> dict[str, Any] | None: ...

    def list(self, status: str | None = None) -> list[dict[str, Any]]: ...

    def update(self, approval_id: str, fields: dict[str, Any]) -> None: ...

    def decide_atomic(
        self,
        approval_id: str,
        *,
        status: str,
        reviewer: str,
        review_note: str | None,
        edited_payload: dict[str, Any] | None,
        final_payload: dict[str, Any],
        final_payload_hash: str,
        mcp_tool: str | None,
        resolved_at: datetime,
    ) -> dict[str, Any] | None:
        """Atomically decide a pending approval; return updated record or None."""

    def claim_for_execution(
        self,
        approval_id: str,
        *,
        execution_key: str,
        claimed_at: datetime,
    ) -> dict[str, Any] | None:
        """Atomically move an approved record to executing; return claimed record or None."""

    def mark_stale_executing_unknown(self, cutoff: datetime) -> builtins.list[dict[str, Any]]:
        """Flag any rows stuck in executing past cutoff as outcome_unknown (never retry)."""

    def expire_stale(self, now: datetime) -> int: ...


class InMemoryApprovalStore:
    """In-memory approval store for unit and integration tests."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._store[record["approval_id"]] = dict(record)

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._store.get(approval_id)
            return dict(rec) if rec is not None else None

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._store.values())
            if status:
                items = [i for i in items if i["status"] == status]
            items.sort(key=lambda i: str(i.get("created_at", "")), reverse=True)
            return [dict(i) for i in items]

    def update(self, approval_id: str, fields: dict[str, Any]) -> None:
        with self._lock:
            if approval_id in self._store:
                self._store[approval_id].update(fields)

    def decide_atomic(
        self,
        approval_id: str,
        *,
        status: str,
        reviewer: str,
        review_note: str | None,
        edited_payload: dict[str, Any] | None,
        final_payload: dict[str, Any],
        final_payload_hash: str,
        mcp_tool: str | None,
        resolved_at: datetime,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._store.get(approval_id)
            if rec is None or rec["status"] != ApprovalStatus.PENDING.value:
                return None
            rec.update(
                {
                    "status": status,
                    "reviewer": reviewer,
                    "review_note": review_note,
                    "edited_payload": edited_payload,
                    "final_payload": final_payload,
                    "final_payload_hash": final_payload_hash,
                    "mcp_tool": mcp_tool,
                    "resolved_at": resolved_at.isoformat(),
                }
            )
            return dict(rec)

    def claim_for_execution(
        self,
        approval_id: str,
        *,
        execution_key: str,
        claimed_at: datetime,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._store.get(approval_id)
            if rec is None or rec["status"] != ApprovalStatus.APPROVED.value:
                return None
            rec["status"] = ApprovalStatus.EXECUTING.value
            rec["execution_key"] = execution_key
            rec["claimed_at"] = claimed_at.isoformat()
            return dict(rec)

    def mark_stale_executing_unknown(self, cutoff: datetime) -> builtins.list[dict[str, Any]]:
        flagged: list[dict[str, Any]] = []
        with self._lock:
            for rec in self._store.values():
                if rec["status"] != ApprovalStatus.EXECUTING.value:
                    continue
                claimed_raw = rec.get("claimed_at")
                if not claimed_raw:
                    continue
                if datetime.fromisoformat(str(claimed_raw)) < cutoff:
                    rec["status"] = ApprovalStatus.OUTCOME_UNKNOWN.value
                    rec["execution_error"] = (
                        "Process stopped or timed out while executing; manual verification required"
                    )
                    flagged.append(dict(rec))
        return flagged

    def expire_stale(self, now: datetime) -> int:
        count = 0
        with self._lock:
            for rec in self._store.values():
                if (
                    rec["status"] == ApprovalStatus.PENDING.value
                    and now > datetime.fromisoformat(str(rec["expires_at"]))
                ):
                    rec["status"] = ApprovalStatus.EXPIRED.value
                    count += 1
        return count


_SELECT_COLS = (
    "approval_id, task_id, trace_id, agent_id, action_type, autonomy_level, "
    "summary, draft_payload, edited_payload, payload_hash, status, reviewer, "
    "review_note, expires_at, created_at, resolved_at, mcp_tool, final_payload, "
    "final_payload_hash, execution_key, claimed_at, executed_at, execution_result, "
    "execution_error"
)


def _iso_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


class PostgresApprovalStore:
    """PostgreSQL-backed approval store using the approvals table."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def _row_to_dict(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "approval_id": str(row[0]),
            "task_id": str(row[1]) if row[1] else None,
            "trace_id": row[2],
            "agent_id": row[3],
            "action_type": row[4],
            "autonomy_level": row[5],
            "summary": row[6],
            "draft_payload": row[7],
            "edited_payload": row[8],
            "payload_hash": row[9],
            "status": row[10],
            "reviewer": row[11],
            "review_note": row[12],
            "expires_at": _iso_or_none(row[13]),
            "created_at": _iso_or_none(row[14]),
            "resolved_at": _iso_or_none(row[15]),
            "mcp_tool": row[16],
            "final_payload": row[17],
            "final_payload_hash": row[18],
            "execution_key": str(row[19]) if row[19] else None,
            "claimed_at": _iso_or_none(row[20]),
            "executed_at": _iso_or_none(row[21]),
            "execution_result": row[22],
            "execution_error": row[23],
            "approval_token": None,  # nosec B105
        }

    def create(self, record: dict[str, Any]) -> None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO approvals (
                    approval_id, task_id, trace_id, agent_id, action_type,
                    autonomy_level, summary, draft_payload, payload_hash,
                    status, expires_at, created_at, mcp_tool
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
                """,
                (
                    record["approval_id"],
                    record["task_id"],
                    record["trace_id"],
                    record["agent_id"],
                    record["action_type"],
                    record["autonomy_level"],
                    record["summary"],
                    json.dumps(record["draft_payload"], default=str),
                    record["payload_hash"],
                    record["status"],
                    record["expires_at"],
                    record["created_at"],
                    record.get("mcp_tool"),
                ),
            )
            conn.commit()

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_SELECT_COLS} FROM approvals WHERE approval_id = %s",  # nosec B608
                (approval_id,),
            )
            row = cur.fetchone()
        return self._row_to_dict(row) if row else None

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        query = f"SELECT {_SELECT_COLS} FROM approvals"  # nosec B608
        params: tuple[Any, ...] = ()
        if status:
            query += " WHERE status = %s"
            params = (status,)
        query += " ORDER BY created_at DESC LIMIT 200"
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update(self, approval_id: str, fields: dict[str, Any]) -> None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE approvals
                SET status = COALESCE(%s, status),
                    edited_payload = COALESCE(%s::jsonb, edited_payload),
                    reviewer = COALESCE(%s, reviewer),
                    review_note = COALESCE(%s, review_note),
                    resolved_at = COALESCE(%s, resolved_at),
                    executed_at = COALESCE(%s, executed_at),
                    execution_result = COALESCE(%s::jsonb, execution_result),
                    execution_error = COALESCE(%s, execution_error)
                WHERE approval_id = %s
                """,
                (
                    fields.get("status"),
                    json.dumps(fields["edited_payload"], default=str)
                    if fields.get("edited_payload") is not None
                    else None,
                    fields.get("reviewer"),
                    fields.get("review_note"),
                    fields.get("resolved_at"),
                    fields.get("executed_at"),
                    json.dumps(fields["execution_result"], default=str)
                    if fields.get("execution_result") is not None
                    else None,
                    fields.get("execution_error"),
                    approval_id,
                ),
            )
            conn.commit()

    def decide_atomic(
        self,
        approval_id: str,
        *,
        status: str,
        reviewer: str,
        review_note: str | None,
        edited_payload: dict[str, Any] | None,
        final_payload: dict[str, Any],
        final_payload_hash: str,
        mcp_tool: str | None,
        resolved_at: datetime,
    ) -> dict[str, Any] | None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE approvals
                SET status = %s,
                    reviewer = %s,
                    review_note = %s,
                    edited_payload = %s::jsonb,
                    final_payload = %s::jsonb,
                    final_payload_hash = %s,
                    mcp_tool = %s,
                    resolved_at = %s
                WHERE approval_id = %s AND status = %s
                RETURNING {_SELECT_COLS}
                """,  # nosec B608
                (
                    status,
                    reviewer,
                    review_note,
                    json.dumps(edited_payload, default=str)
                    if edited_payload is not None
                    else None,
                    json.dumps(final_payload, default=str),
                    final_payload_hash,
                    mcp_tool,
                    resolved_at,
                    approval_id,
                    ApprovalStatus.PENDING.value,
                ),
            )
            row = cur.fetchone()
            conn.commit()
        return self._row_to_dict(row) if row else None

    def claim_for_execution(
        self,
        approval_id: str,
        *,
        execution_key: str,
        claimed_at: datetime,
    ) -> dict[str, Any] | None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE approvals
                SET status = %s,
                    execution_key = %s,
                    claimed_at = %s
                WHERE approval_id = %s AND status = %s
                RETURNING {_SELECT_COLS}
                """,  # nosec B608
                (
                    ApprovalStatus.EXECUTING.value,
                    execution_key,
                    claimed_at,
                    approval_id,
                    ApprovalStatus.APPROVED.value,
                ),
            )
            row = cur.fetchone()
            conn.commit()
        return self._row_to_dict(row) if row else None

    def mark_stale_executing_unknown(self, cutoff: datetime) -> builtins.list[dict[str, Any]]:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE approvals
                SET status = %s,
                    execution_error = %s
                WHERE status = %s AND claimed_at < %s
                RETURNING {_SELECT_COLS}
                """,  # nosec B608
                (
                    ApprovalStatus.OUTCOME_UNKNOWN.value,
                    "Process stopped or timed out while executing; manual verification required",
                    ApprovalStatus.EXECUTING.value,
                    cutoff,
                ),
            )
            rows = cur.fetchall()
            conn.commit()
        return [self._row_to_dict(r) for r in rows]

    def expire_stale(self, now: datetime) -> int:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE approvals
                SET status = %s
                WHERE status = %s AND expires_at < %s
                """,
                (ApprovalStatus.EXPIRED.value, ApprovalStatus.PENDING.value, now),
            )
            count = cur.rowcount or 0
            conn.commit()
        return int(count)
