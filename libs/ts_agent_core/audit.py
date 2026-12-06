"""Immutable hash-chained audit log writer."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import psycopg


def compute_event_hash(
    *,
    prev_hash: str | None,
    trace_id: str,
    agent_id: str,
    event_type: str,
    action: str,
    payload: dict[str, Any],
    status: str,
) -> str:
    """Compute deterministic SHA-256 hash chaining this event to the previous event."""
    canonical = json.dumps(
        {
            "prev_hash": prev_hash or "",
            "trace_id": trace_id,
            "agent_id": agent_id,
            "event_type": event_type,
            "action": action,
            "payload": payload,
            "status": status,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditLogger:
    """Append-only audit event writer backed by PostgreSQL."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def record(
        self,
        *,
        trace_id: str,
        agent_id: str,
        event_type: str,
        action: str,
        payload: dict[str, Any] | None = None,
        status: str = "ok",
    ) -> str:
        """Append an immutable audit event and return its event_hash."""
        clean_payload = payload or {}
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute("SELECT event_hash FROM audit_events ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            prev_hash: str | None = row[0] if row else None
            event_hash = compute_event_hash(
                prev_hash=prev_hash,
                trace_id=trace_id,
                agent_id=agent_id,
                event_type=event_type,
                action=action,
                payload=clean_payload,
                status=status,
            )
            cur.execute(
                """
                INSERT INTO audit_events
                    (trace_id, agent_id, event_type, action, payload, status, prev_hash, event_hash)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                """,
                (
                    trace_id,
                    agent_id,
                    event_type,
                    action,
                    json.dumps(clean_payload, default=str),
                    status,
                    prev_hash,
                    event_hash,
                ),
            )
            conn.commit()
        return event_hash


class InMemoryAuditLogger:
    """In-memory hash-chained audit logger for unit tests."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(
        self,
        *,
        trace_id: str,
        agent_id: str,
        event_type: str,
        action: str,
        payload: dict[str, Any] | None = None,
        status: str = "ok",
    ) -> str:
        clean_payload = payload or {}
        prev_hash = self.events[-1]["event_hash"] if self.events else None
        event_hash = compute_event_hash(
            prev_hash=prev_hash,
            trace_id=trace_id,
            agent_id=agent_id,
            event_type=event_type,
            action=action,
            payload=clean_payload,
            status=status,
        )
        self.events.append(
            {
                "trace_id": trace_id,
                "agent_id": agent_id,
                "event_type": event_type,
                "action": action,
                "payload": clean_payload,
                "status": status,
                "prev_hash": prev_hash,
                "event_hash": event_hash,
            }
        )
        return event_hash
