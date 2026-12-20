"""Shared container entrypoint for TS-Office agents (healthcheck + Redis Streams worker)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from typing import Any

import psycopg
import redis
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.bus import MessageBus
from ts_agent_core.logging import configure_logging, get_logger
from ts_agent_core.models import TaskMessage, TaskStatus

_MAX_HOPS = 8
ExtraBackgroundTask = Callable[[], Coroutine[Any, Any, None]]


def record_heartbeat(db_url: str | None, agent_id: str, status: str = "healthy") -> None:
    """Upsert agent heartbeat into Postgres agent_heartbeats table (best-effort)."""
    if not db_url:
        return
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO agent_heartbeats (agent_id, status, last_seen)
            VALUES (%s, %s, NOW())
            ON CONFLICT (agent_id) DO UPDATE SET
                status = EXCLUDED.status,
                last_seen = NOW()
            """,
            (agent_id, status),
        )
        conn.commit()


def record_task_state(
    db_url: str | None,
    task: TaskMessage,
    *,
    status: TaskStatus,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Upsert task lifecycle state into Postgres tasks table (best-effort)."""
    if not db_url:
        return
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tasks (
                task_id, trace_id, parent_task_id, source_agent, target_agent,
                task_type, status, priority, payload, result, error, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, NOW())
            ON CONFLICT (task_id) DO UPDATE SET
                status = EXCLUDED.status,
                result = COALESCE(EXCLUDED.result, tasks.result),
                error = EXCLUDED.error,
                updated_at = NOW()
            """,
            (
                str(task.task_id),
                task.trace_id,
                str(task.parent_task_id) if task.parent_task_id else None,
                task.source_agent,
                task.target_agent,
                task.task_type,
                status.value,
                task.priority,
                json.dumps(task.payload, default=str),
                json.dumps(result, default=str) if result is not None else None,
                error,
            ),
        )
        conn.commit()


def dispatch_downstream_tasks(
    bus: MessageBus,
    parent_task: TaskMessage,
    source_agent: str,
    result: dict[str, Any] | None,
) -> list[str]:
    """Publish any downstream_tasks returned by an agent onto Redis Streams."""
    if not isinstance(result, dict):
        return []
    downstream = result.get("downstream_tasks")
    if not isinstance(downstream, list) or not downstream:
        return []
    if parent_task.hop_count >= _MAX_HOPS:
        return []

    dispatched: list[str] = []
    for item in downstream:
        if not isinstance(item, dict):
            continue
        target_agent = str(item.get("target_agent", "")).strip()
        task_type = str(item.get("task_type", "")).strip()
        if not target_agent or not task_type:
            continue
        child = TaskMessage(
            trace_id=parent_task.trace_id,
            parent_task_id=parent_task.task_id,
            source_agent=source_agent,
            target_agent=target_agent,
            task_type=task_type,
            priority=int(item.get("priority", 5)),
            hop_count=parent_task.hop_count + 1,
            payload=dict(item.get("payload", {})),
        )
        bus.publish(child)
        dispatched.append(f"{target_agent}:{task_type}")
    return dispatched


async def process_single_message(
    agent: BaseAgent,
    bus: MessageBus,
    msg_id: str,
    task: TaskMessage,
    *,
    group: str = "workers",
    db_url: str | None = None,
) -> str:
    """Execute one bus message with task-table tracking, downstream dispatch, and DLQ."""
    with suppress(Exception):
        await asyncio.to_thread(record_task_state, db_url, task, status=TaskStatus.IN_PROGRESS)
    try:
        result = await agent.run_task(task)
        await asyncio.to_thread(dispatch_downstream_tasks, bus, task, agent.agent_id, result)
        with suppress(Exception):
            await asyncio.to_thread(
                record_task_state, db_url, task, status=TaskStatus.COMPLETED, result=result
            )
        await asyncio.to_thread(bus.ack, agent.agent_id, msg_id, group)
        return "completed"
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        with suppress(Exception):
            await asyncio.to_thread(
                record_task_state, db_url, task, status=TaskStatus.FAILED, error=err_msg
            )
        await asyncio.to_thread(bus.publish_dlq, task, f"handler_error:{err_msg[:200]}")
        await asyncio.to_thread(bus.ack, agent.agent_id, msg_id, group)
        return "dlq"


def create_agent_service(
    agent: BaseAgent,
    redis_url: str | None = None,
    extra_tasks: list[ExtraBackgroundTask] | None = None,
) -> FastAPI:
    """Wrap a BaseAgent in a FastAPI app with /health, /metrics, and background bus consumer."""
    configure_logging(f"agent-{agent.agent_id}")
    log = get_logger(f"runner.{agent.agent_id}", agent_id=agent.agent_id)
    r_url: str = redis_url or os.getenv("REDIS_URL") or "redis://redis:6379/0"
    db_url: str | None = os.getenv("DATABASE_URL")

    async def _worker_loop() -> None:
        r_client: redis.Redis[Any] = redis.Redis.from_url(r_url)
        bus = MessageBus(r_client)
        consumer_name = f"{agent.agent_id}-1"
        with suppress(Exception):
            await asyncio.to_thread(record_heartbeat, db_url, agent.agent_id, "healthy")
        # Recover any stale pending messages from a prior crash.
        reclaimed = await asyncio.to_thread(bus.reclaim_stale, agent.agent_id, consumer_name)
        for msg_id, task in reclaimed:
            await process_single_message(agent, bus, msg_id, task, db_url=db_url)
        while True:
            try:
                with suppress(Exception):
                    await asyncio.to_thread(record_heartbeat, db_url, agent.agent_id, "healthy")
                messages = await asyncio.to_thread(
                    bus.consume, agent.agent_id, consumer_name, "workers", 5, 2000
                )
                for msg_id, task in messages:
                    outcome = await process_single_message(
                        agent, bus, msg_id, task, db_url=db_url
                    )
                    if outcome == "dlq":
                        log.warning(
                            "task_routed_to_dlq", trace_id=task.trace_id, task_type=task.task_type
                        )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.warning("worker_loop_error", error=str(exc))
                await asyncio.sleep(2.0)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        bg_tasks = [asyncio.create_task(_worker_loop())]
        for coro_fn in extra_tasks or []:
            bg_tasks.append(asyncio.create_task(coro_fn()))
        yield
        for t in bg_tasks:
            t.cancel()
            with suppress(asyncio.CancelledError):
                await t

    app = FastAPI(title=f"TS-Office Agent: {agent.agent_id}", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "agent_id": agent.agent_id}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
