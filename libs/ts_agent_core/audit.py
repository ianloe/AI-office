"""Immutable hash-chained audit log writer with advisory locking and chain verification."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

SGT = ZoneInfo("Asia/Singapore")
_AUDIT_LOCK_ID = 730419
_SENSITIVE_KEYS = frozenset({"body", "content", "raw_body", "draft_text", "arguments"})


def redact_audit_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Replace sensitive or bulky payload fields with SHA-256 digests for PDPA compliance."""
    cleaned: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _SENSITIVE_KEYS:
            serialised = json.dumps(v, sort_keys=True, default=str)
            cleaned[f"{k}_sha256"] = hashlib.sha256(serialised.encode("utf-8")).hexdigest()
        else:
            cleaned[k] = v
    return cleaned


def compute_event_hash(
    *,
    prev_hash: str | None,
    trace_id: str,
    agent_id: str,
    event_type: str,
    action: str,
    payload: dict[str, Any],
    status: str,
    created_at: str = "",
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
            "created_at": created_at,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_chain(events: list[dict[str, Any]]) -> tuple[bool, int | None]:
    """Verify hash-chain continuity and integrity across ordered audit events."""
    expected_prev: str | None = None
    for idx, ev in enumerate(events):
        if ev.get("prev_hash") != expected_prev:
            return False, idx
        recomputed = compute_event_hash(
            prev_hash=ev.get("prev_hash"),
            trace_id=str(ev.get("trace_id", "")),
            agent_id=str(ev.get("agent_id", "")),
            event_type=str(ev.get("event_type", "")),
            action=str(ev.get("action", "")),
            payload=dict(ev.get("payload", {})),
            status=str(ev.get("status", "ok")),
            created_at=str(ev.get("created_at", "")),
        )
        if ev.get("event_hash") != recomputed:
            return False, idx
        expected_prev = str(ev.get("event_hash"))
    return True, None


class AuditLogger:
    """Append-only audit event writer backed by PostgreSQL with advisory locking."""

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
        """Append an immutable audit event under a transaction-scoped advisory lock."""
        clean_payload = redact_audit_payload(payload or {})
        created_at = datetime.now(tz=SGT).isoformat()
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_AUDIT_LOCK_ID,))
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
                created_at=created_at,
            )
            cur.execute(
                """
                INSERT INTO audit_events
                    (trace_id, agent_id, event_type, action, payload,
                     status, prev_hash, event_hash, created_at)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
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
                    created_at,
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
        clean_payload = redact_audit_payload(payload or {})
        created_at = datetime.now(tz=SGT).isoformat()
        prev_hash = self.events[-1]["event_hash"] if self.events else None
        event_hash = compute_event_hash(
            prev_hash=prev_hash,
            trace_id=trace_id,
            agent_id=agent_id,
            event_type=event_type,
            action=action,
            payload=clean_payload,
            status=status,
            created_at=created_at,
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
                "created_at": created_at,
            }
        )
        return event_hash
