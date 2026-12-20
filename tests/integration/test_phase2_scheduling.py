"""Phase 2 tests: timed schedules, mailbox polling dedup, DLQ handling, expiry loop."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from agents.enquiry.agent import EnquiryAgent
from agents.enquiry.poller import InMemoryProcessedEmailStore, poll_inbox_once
from agents.orchestrator.scheduler import InMemoryJobRunStore, run_scheduler_tick
from agents.runner import process_single_message
from services.approval_gateway.store import InMemoryApprovalStore
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.tokens import issue_agent_token
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.bus import DLQ_STREAM, MessageBus, stream_name
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import ApprovalStatus, TaskMessage

SGT = ZoneInfo("Asia/Singapore")


def test_scheduler_dispatches_once_per_window() -> None:
    class _AckFakeRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.acked: list[tuple[str, str, str]] = []

        def xack(self, stream: str, group: str, msg_id: str) -> int:
            self.acked.append((stream, group, msg_id))
            return 1

    fake_redis = _AckFakeRedis()
    bus = MessageBus(fake_redis)  # type: ignore[arg-type]
    store = InMemoryJobRunStore()
    schedules = {
        "daily_briefing_sgt": "07:30",
        "weekly_summary_day": "Friday",
        "weekly_summary_sgt": "16:30",
        "stale_deal_days": 14,
    }

    # Friday 2026-12-18 16:35 SGT -> all 5 jobs due
    friday_pm = datetime(2026, 12, 18, 16, 35, tzinfo=SGT)
    first = run_scheduler_tick(now=friday_pm, bus=bus, store=store, schedules=schedules)
    assert len(first) == 5
    assert any(j.startswith("daily_briefing:") for j in first)
    assert any(j.startswith("weekly_summary:") for j in first)
    assert any(j.startswith("check_stale_deals:") for j in first)
    assert any(j.startswith("check_overdue_invoices:") for j in first)
    assert any(j.startswith("governance_audit_review:") for j in first)

    # Second tick in the same window -> zero duplicates
    second = run_scheduler_tick(now=friday_pm, bus=bus, store=store, schedules=schedules)
    assert second == []
    assert len(fake_redis.streams[stream_name("orchestrator")]) == 2
    assert len(fake_redis.streams[stream_name("crm")]) == 1
    assert len(fake_redis.streams[stream_name("finance")]) == 1
    assert len(fake_redis.streams[stream_name("governance")]) == 1


@pytest.mark.asyncio
async def test_mail_poller_deduplicates_uids() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    class _AckFakeRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.acked: list[tuple[str, str, str]] = []

        def xack(self, stream: str, group: str, msg_id: str) -> int:
            self.acked.append((stream, group, msg_id))
            return 1

    fake_redis = _AckFakeRedis()
    bus = MessageBus(fake_redis)  # type: ignore[arg-type]
    email_store = InMemoryProcessedEmailStore()

    state = ConnectorState(
        emails={
            "uid-1": {"id": "uid-1", "from": "a@example.sg", "subject": "One", "body": "Hello"},
            "uid-2": {"id": "uid-2", "from": "b@example.sg", "subject": "Two", "body": "Hi"},
        }
    )
    _, handlers = build_stateful_handlers(state)
    mcp_app = create_mcp_app(settings=cfg, audit_logger=audit, handlers=handlers)
    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    agent = EnquiryAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="enquiry", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        mcp_agent_token=issue_agent_token("enquiry"),
    )

    enqueued_first = await poll_inbox_once(agent=agent, bus=bus, store=email_store)
    assert set(enqueued_first) == {"uid-1", "uid-2"}
    assert len(fake_redis.streams[stream_name("enquiry")]) == 2

    # Second poll with same unread messages -> zero duplicates enqueued
    enqueued_second = await poll_inbox_once(agent=agent, bus=bus, store=email_store)
    assert enqueued_second == []
    assert len(fake_redis.streams[stream_name("enquiry")]) == 2

    await mcp_http.aclose()


@pytest.mark.asyncio
async def test_runner_routes_poison_task_to_dlq() -> None:
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    class _AckFakeRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.acked: list[tuple[str, str, str]] = []

        def xack(self, stream: str, group: str, msg_id: str) -> int:
            self.acked.append((stream, group, msg_id))
            return 1

    fake_redis = _AckFakeRedis()
    bus = MessageBus(fake_redis)  # type: ignore[arg-type]

    class _BoomAgent(EnquiryAgent):
        async def handle_task(self, task: TaskMessage) -> dict[str, object]:
            raise RuntimeError("boom")

    boom = _BoomAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="enquiry", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
    )
    task = TaskMessage(source_agent="test", target_agent="enquiry", task_type="boom")
    outcome = await process_single_message(boom, bus, "1-0", task)
    assert outcome == "dlq"
    assert len(fake_redis.streams[DLQ_STREAM]) == 1


def test_approval_store_expiry_and_stale_executing_recovery() -> None:
    store = InMemoryApprovalStore()
    now = datetime.now(tz=SGT)
    store.create(
        {
            "approval_id": "exp-1",
            "status": ApprovalStatus.PENDING.value,
            "expires_at": (now - timedelta(minutes=5)).isoformat(),
        }
    )
    store.create(
        {
            "approval_id": "stuck-1",
            "status": ApprovalStatus.EXECUTING.value,
            "claimed_at": (now - timedelta(minutes=5)).isoformat(),
            "expires_at": (now + timedelta(hours=1)).isoformat(),
        }
    )
    assert store.expire_stale(now) == 1
    assert store.get("exp-1")["status"] == ApprovalStatus.EXPIRED.value  # type: ignore[index]

    flagged = store.mark_stale_executing_unknown(now - timedelta(seconds=60))
    assert len(flagged) == 1
    assert store.get("stuck-1")["status"] == ApprovalStatus.OUTCOME_UNKNOWN.value  # type: ignore[index]
