"""Approval persistence stores (PostgreSQL for production, in-memory for tests)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import psycopg

from ts_agent_core.models import ApprovalStatus

SGT = ZoneInfo("Asia/Singapore")


class ApprovalStore(Protocol):
    """Persistence interface for L0/L1 approval records."""

    def create(self, record: dict[str, Any]) -> None: ...

    def get(self, approval_id: str) -> dict[str, Any] | None: ...

    def list(self, status: str | None = None) -> list[dict[str, Any]]: ...

    def update(self, approval_id: str, fields: dict[str, Any]) -> None: ...

    def expire_stale(self, now: datetime) -> int: ...


class InMemoryApprovalStore:
    """In-memory approval store for unit and integration tests."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    def create(self, record: dict[str, Any]) -> None:
        self._store[record["approval_id"]] = dict(record)

    def get(self, approval_id: str) -> dict[str, Any] | None:
        rec = self._store.get(approval_id)
        return dict(rec) if rec is not None else None

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        items = list(self._store.values())
        if status:
            items = [i for i in items if i["status"] == status]
        return [dict(i) for i in items]

    def update(self, approval_id: str, fields: dict[str, Any]) -> None:
        if approval_id in self._store:
            self._store[approval_id].update(fields)

    def expire_stale(self, now: datetime) -> int:
        count = 0
        for rec in self._store.values():
            if (
                rec["status"] == ApprovalStatus.PENDING.value
                and now > datetime.fromisoformat(str(rec["expires_at"]))
            ):
                rec["status"] = ApprovalStatus.EXPIRED.value
                count += 1
        return count


class PostgresApprovalStore:
    """PostgreSQL-backed approval store using the approvals table."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def create(self, record: dict[str, Any]) -> None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO approvals (
                    approval_id, task_id, trace_id, agent_id, action_type,
                    autonomy_level, summary, draft_payload, payload_hash,
                    status, expires_at, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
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
                ),
            )
            conn.commit()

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
            "expires_at": row[13].isoformat() if hasattr(row[13], "isoformat") else str(row[13]),
            "created_at": row[14].isoformat() if hasattr(row[14], "isoformat") else str(row[14]),
            "resolved_at": (
                row[15].isoformat()
                if row[15] is not None and hasattr(row[15], "isoformat")
                else row[15]
            ),
            "approval_token": None,  # nosec B105
        }

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT approval_id, task_id, trace_id, agent_id, action_type,
                       autonomy_level, summary, draft_payload, edited_payload,
                       payload_hash, status, reviewer, review_note,
                       expires_at, created_at, resolved_at
                FROM approvals WHERE approval_id = %s
                """,
                (approval_id,),
            )
            row = cur.fetchone()
        return self._row_to_dict(row) if row else None

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        query = (
            "SELECT approval_id, task_id, trace_id, agent_id, action_type, "
            "autonomy_level, summary, draft_payload, edited_payload, "
            "payload_hash, status, reviewer, review_note, "
            "expires_at, created_at, resolved_at FROM approvals"
        )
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
                    resolved_at = COALESCE(%s, resolved_at)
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
                    approval_id,
                ),
            )
            conn.commit()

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
