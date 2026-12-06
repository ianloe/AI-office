"""Structured JSON logging and Prometheus metrics for TS-Office."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from prometheus_client import Counter, Histogram

AGENT_REQUESTS = Counter(
    "ts_agent_requests_total",
    "Total tasks processed by an agent",
    ["agent_id", "task_type", "status"],
)
AGENT_TOKENS = Counter(
    "ts_agent_tokens_total",
    "Total LLM tokens consumed",
    ["agent_id", "provider", "model", "direction"],
)
AGENT_COST_SGD = Counter(
    "ts_agent_cost_sgd_total",
    "Total estimated LLM spend in SGD",
    ["agent_id", "provider", "model"],
)
AGENT_TASK_DURATION = Histogram(
    "ts_agent_task_duration_seconds",
    "Time spent processing a task",
    ["agent_id", "task_type"],
)


def configure_logging(service_name: str, level: str = "INFO") -> None:
    """Configure structlog for JSON output in Asia/Singapore timezone."""
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, level.upper(), logging.INFO),
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=False),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(service=service_name)


def get_logger(name: str, **initial_context: Any) -> structlog.stdlib.BoundLogger:
    """Return a bound structured logger."""
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    if initial_context:
        logger = logger.bind(**initial_context)
    return logger
