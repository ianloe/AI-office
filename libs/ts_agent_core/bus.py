"""Redis Streams message bus with consumer groups and dead-letter queue."""

from __future__ import annotations

import json
from typing import Any

import redis

from ts_agent_core.models import TaskMessage

DLQ_STREAM = "ts:stream:dlq"
MAX_HOPS = 10


def stream_name(agent_id: str) -> str:
    """Return Redis stream key for a target agent."""
    return f"ts:stream:{agent_id}"


class MessageBus:
    """Durable task queue over Redis Streams."""

    def __init__(self, redis_client: redis.Redis[Any]) -> None:
        self.redis = redis_client

    def publish(self, message: TaskMessage) -> str:
        """Publish a TaskMessage to the target agent's stream (or DLQ if hop limit exceeded)."""
        if message.hop_count > MAX_HOPS:
            entry_id = self.redis.xadd(
                DLQ_STREAM,
                {"reason": "max_hops_exceeded", "payload": message.model_dump_json()},
            )
            return str(entry_id)

        entry_id = self.redis.xadd(
            stream_name(message.target_agent),
            {"payload": message.model_dump_json()},
        )
        return str(entry_id)

    def ensure_group(self, agent_id: str, group: str = "workers") -> None:
        """Create consumer group idempotently."""
        try:
            self.redis.xgroup_create(stream_name(agent_id), group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def consume(
        self,
        agent_id: str,
        consumer: str,
        group: str = "workers",
        count: int = 1,
        block_ms: int = 2000,
    ) -> list[tuple[str, TaskMessage]]:
        """Read pending/new messages for an agent."""
        self.ensure_group(agent_id, group)
        entries: Any = self.redis.xreadgroup(
            group,
            consumer,
            {stream_name(agent_id): ">"},
            count=count,
            block=block_ms,
        )
        results: list[tuple[str, TaskMessage]] = []
        for _stream, messages in entries or []:
            for msg_id, fields in messages:
                raw_payload = fields.get(b"payload") or fields.get("payload")
                if isinstance(raw_payload, bytes):
                    raw_payload = raw_payload.decode("utf-8")
                task = TaskMessage.model_validate(json.loads(raw_payload))
                decoded_id = msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id)
                results.append((decoded_id, task))
        return results

    def ack(self, agent_id: str, msg_id: str, group: str = "workers") -> None:
        """Acknowledge successful processing of a message."""
        self.redis.xack(stream_name(agent_id), group, msg_id)  # type: ignore[no-untyped-call]
