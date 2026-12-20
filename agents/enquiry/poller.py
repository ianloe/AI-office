"""Inbound mailbox poller for Enquiry Agent (uses read-only email.list_unread scope)."""

from __future__ import annotations

import asyncio
from typing import Any, Protocol
from uuid import uuid4

import psycopg

from agents.enquiry.agent import EnquiryAgent
from ts_agent_core.bus import MessageBus
from ts_agent_core.logging import get_logger
from ts_agent_core.models import TaskMessage

log = get_logger("enquiry.poller")


class ProcessedEmailStore(Protocol):
    """Deduplication store preventing re-triage of already-seen IMAP UIDs."""

    def mark_if_new(self, mailbox: str, uid: str, message_id: str | None = None) -> bool:
        """Return True if newly recorded; False if already processed."""


class InMemoryProcessedEmailStore:
    """In-memory processed email UID store for tests."""

    def __init__(self) -> None:
        self._seen: set[tuple[str, str]] = set()

    def mark_if_new(self, mailbox: str, uid: str, message_id: str | None = None) -> bool:
        key = (mailbox, uid)
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


class PostgresProcessedEmailStore:
    """PostgreSQL-backed processed email UID store using processed_emails table."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def mark_if_new(self, mailbox: str, uid: str, message_id: str | None = None) -> bool:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO processed_emails (mailbox, uid, message_id)
                VALUES (%s, %s, %s)
                ON CONFLICT (mailbox, uid) DO NOTHING
                """,
                (mailbox, uid, message_id),
            )
            inserted = (cur.rowcount or 0) > 0
            conn.commit()
        return inserted


async def poll_inbox_once(
    *,
    agent: EnquiryAgent,
    bus: MessageBus,
    store: ProcessedEmailStore,
    mailbox: str = "INBOX",
    limit: int = 20,
) -> list[str]:
    """Fetch unread messages via mcp-gateway and enqueue triage tasks for unseen UIDs."""
    trace_id = f"poll-{uuid4().hex[:8]}"
    resp = await agent.call_tool(
        trace_id=trace_id,
        tool_name="email.list_unread",
        arguments={"limit": limit},
    )
    messages: list[dict[str, Any]] = resp.result.get("messages", [])
    enqueued: list[str] = []
    for msg in messages:
        uid = str(msg.get("id", "")).strip()
        if not uid:
            continue
        if not store.mark_if_new(mailbox, uid, msg.get("message_id")):
            continue
        task = TaskMessage(
            trace_id=f"mail-{uid}-{uuid4().hex[:6]}",
            source_agent="mail_poller",
            target_agent="enquiry",
            task_type="triage_enquiry",
            payload={"message_id": uid},
        )
        bus.publish(task)
        enqueued.append(uid)
    return enqueued


async def mail_poll_loop(
    *,
    agent: EnquiryAgent,
    bus: MessageBus,
    store: ProcessedEmailStore,
    interval_seconds: float = 60.0,
) -> None:
    """Continuously poll INBOX via mcp-gateway and enqueue unseen emails for triage."""
    while True:
        try:
            enqueued = await poll_inbox_once(agent=agent, bus=bus, store=store)
            if enqueued:
                log.info("inbox_emails_enqueued", uids=enqueued)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            log.warning("mail_poll_error", error=str(exc))
        await asyncio.sleep(interval_seconds)
