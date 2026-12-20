"""Redis Streams message bus with HMAC-signed TaskMessages and dead-letter queue."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import redis

from ts_agent_core.models import TaskMessage
from ts_agent_core.secrets import require_secret

DLQ_STREAM = "ts:stream:dlq"
MAX_HOPS = 10


def stream_name(agent_id: str) -> str:
    """Return Redis stream key for a target agent."""
    return f"ts:stream:{agent_id}"


def sign_task_message(message: TaskMessage) -> str:
    """Compute HMAC-SHA256 signature over immutable TaskMessage routing fields."""
    secret = require_secret("BUS_SIGNING_SECRET", min_length=32).encode("utf-8")
    canonical = json.dumps(
        {
            "task_id": str(message.task_id),
            "trace_id": message.trace_id,
            "source_agent": message.source_agent,
            "target_agent": message.target_agent,
            "task_type": message.task_type,
            "hop_count": message.hop_count,
            "payload": message.payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_task_message(message: TaskMessage) -> bool:
    """Verify TaskMessage HMAC-SHA256 signature in constant time."""
    if not message.signature:
        return False
    expected = sign_task_message(message)
    return hmac.compare_digest(message.signature, expected)


class MessageBus:
    """Durable, authenticated task queue over Redis Streams."""

    def __init__(self, redis_client: redis.Redis[Any]) -> None:
        self.redis = redis_client

    def publish(self, message: TaskMessage) -> str:
        """Sign and publish a TaskMessage to target stream (or DLQ if hop limit exceeded)."""
        if not message.signature:
            message.signature = sign_task_message(message)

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
        """Read and verify signed messages for an agent; reject forged messages to DLQ."""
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
                decoded_id = msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id)
                raw_payload = fields.get(b"payload") or fields.get("payload")
                if isinstance(raw_payload, bytes):
                    raw_payload = raw_payload.decode("utf-8")
                task = TaskMessage.model_validate(json.loads(raw_payload))
                if not verify_task_message(task):
                    self.redis.xadd(
                        DLQ_STREAM,
                        {"reason": "invalid_signature", "payload": raw_payload},
                    )
                    self.ack(agent_id, decoded_id, group)
                    continue
                results.append((decoded_id, task))
        return results

    def ack(self, agent_id: str, msg_id: str, group: str = "workers") -> None:
        """Acknowledge successful processing of a message."""
        self.redis.xack(stream_name(agent_id), group, msg_id)  # type: ignore[no-untyped-call]

    def publish_dlq(self, message: TaskMessage, reason: str) -> str:
        """Route a failed or poison TaskMessage to the dead-letter stream."""
        entry_id = self.redis.xadd(
            DLQ_STREAM,
            {"reason": reason, "payload": message.model_dump_json()},
        )
        return str(entry_id)

    def reclaim_stale(
        self,
        agent_id: str,
        consumer_name: str,
        group: str = "workers",
        min_idle_ms: int = 60_000,
        count: int = 5,
    ) -> list[tuple[str, TaskMessage]]:
        """Reclaim pending entries left behind after an agent crash using XAUTOCLAIM."""
        self.ensure_group(agent_id, group)
        try:
            res = self.redis.xautoclaim(
                stream_name(agent_id),
                group,
                consumer_name,
                min_idle_ms,
                start_id="0-0",
                count=count,
            )
        except Exception:
            return []
        entries = res[1] if isinstance(res, (list, tuple)) and len(res) >= 2 else []
        tasks: list[tuple[str, TaskMessage]] = []
        for entry_id, fields in entries:
            decoded_id = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
            raw = fields.get(b"payload") or fields.get("payload")
            if raw is None:
                self.ack(agent_id, decoded_id, group)
                continue
            raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            try:
                task = TaskMessage.model_validate_json(raw_str)
            except Exception:
                self.redis.xadd(DLQ_STREAM, {"reason": "malformed_json", "raw": raw_str})
                self.ack(agent_id, decoded_id, group)
                continue
            if not verify_task_message(task):
                self.redis.xadd(DLQ_STREAM, {"reason": "invalid_signature", "payload": raw_str})
                self.ack(agent_id, decoded_id, group)
                continue
            tasks.append((decoded_id, task))
        return tasks
