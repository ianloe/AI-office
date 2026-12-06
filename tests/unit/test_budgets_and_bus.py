"""Unit tests for budget enforcement, pause-all kill switch, and message bus."""

from __future__ import annotations

from typing import Any

import pytest

from ts_agent_core.budgets import (
    PAUSE_ALL_KEY,
    AgentPausedError,
    BudgetAndControlGuard,
    BudgetExceededError,
    agent_pause_key,
)
from ts_agent_core.bus import DLQ_STREAM, MAX_HOPS, MessageBus
from ts_agent_core.config import BudgetLimit
from ts_agent_core.models import TaskMessage


class FakeRedis:
    """Minimal in-memory Redis stub for unit tests."""

    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.streams: dict[str, list[tuple[str, dict[str, Any]]]] = {}

    def get(self, key: str) -> Any:
        return self.kv.get(key)

    def set(self, key: str, value: Any) -> None:
        self.kv[key] = value

    def delete(self, key: str) -> None:
        self.kv.pop(key, None)

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)

    def xadd(self, stream: str, fields: dict[str, Any]) -> str:
        items = self.streams.setdefault(stream, [])
        msg_id = f"{len(items) + 1}-0"
        items.append((msg_id, fields))
        return msg_id


class FakePipeline:
    def __init__(self, parent: FakeRedis) -> None:
        self.parent = parent
        self.ops: list[tuple[str, tuple[Any, ...]]] = []

    def incrby(self, key: str, amount: int) -> None:
        self.ops.append(("incrby", (key, amount)))

    def incrbyfloat(self, key: str, amount: float) -> None:
        self.ops.append(("incrbyfloat", (key, amount)))

    def expire(self, key: str, ttl: int) -> None:
        self.ops.append(("expire", (key, ttl)))

    def execute(self) -> None:
        for op, args in self.ops:
            if op == "incrby":
                k, amt = args
                self.parent.kv[k] = int(self.parent.kv.get(k, 0)) + amt
            elif op == "incrbyfloat":
                k, amt = args
                self.parent.kv[k] = float(self.parent.kv.get(k, 0.0)) + amt


def test_pause_all_and_agent_pause() -> None:
    fake = FakeRedis()
    guard = BudgetAndControlGuard(fake, "enquiry", BudgetLimit())  # type: ignore[arg-type]
    guard.assert_active()

    fake.set(PAUSE_ALL_KEY, "1")
    with pytest.raises(AgentPausedError, match="Global pause-all"):
        guard.assert_active()
    fake.delete(PAUSE_ALL_KEY)

    fake.set(agent_pause_key("enquiry"), "1")
    with pytest.raises(AgentPausedError, match="paused"):
        guard.assert_active()


def test_budget_enforcement() -> None:
    fake = FakeRedis()
    limit = BudgetLimit(daily_sgd_cap=1.0, daily_token_cap=100)
    guard = BudgetAndControlGuard(fake, "enquiry", limit)  # type: ignore[arg-type]
    guard.assert_within_budget()

    guard.record_usage(tokens=120, cost_sgd=0.2)
    with pytest.raises(BudgetExceededError, match="daily token cap"):
        guard.assert_within_budget()


def test_message_bus_dlq_on_max_hops() -> None:
    fake = FakeRedis()
    bus = MessageBus(fake)  # type: ignore[arg-type]
    msg = TaskMessage(
        source_agent="orchestrator",
        target_agent="enquiry",
        task_type="triage",
        hop_count=MAX_HOPS + 1,
    )
    bus.publish(msg)
    assert DLQ_STREAM in fake.streams
    assert len(fake.streams[DLQ_STREAM]) == 1
