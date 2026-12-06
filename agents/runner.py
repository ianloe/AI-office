"""Shared container entrypoint for TS-Office agents (healthcheck + Redis Streams worker)."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, suppress
from typing import Any

import redis
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.bus import MessageBus
from ts_agent_core.logging import configure_logging, get_logger


def create_agent_service(agent: BaseAgent, redis_url: str | None = None) -> FastAPI:
    """Wrap a BaseAgent in a FastAPI app with /health, /metrics, and background bus consumer."""
    configure_logging(f"agent-{agent.agent_id}")
    log = get_logger(f"runner.{agent.agent_id}", agent_id=agent.agent_id)
    r_url: str = redis_url or os.getenv("REDIS_URL") or "redis://redis:6379/0"

    async def _worker_loop() -> None:
        r_client: redis.Redis[Any] = redis.Redis.from_url(r_url)
        bus = MessageBus(r_client)
        consumer_name = f"{agent.agent_id}-1"
        while True:
            try:
                messages = await asyncio.to_thread(
                    bus.consume, agent.agent_id, consumer_name, "workers", 5, 2000
                )
                for msg_id, task in messages:
                    await agent.run_task(task)
                    await asyncio.to_thread(bus.ack, agent.agent_id, msg_id, "workers")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.warning("worker_loop_error", error=str(exc))
                await asyncio.sleep(2.0)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        worker = asyncio.create_task(_worker_loop())
        yield
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker

    app = FastAPI(title=f"TS-Office Agent: {agent.agent_id}", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "agent_id": agent.agent_id}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
