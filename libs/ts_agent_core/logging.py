"""Structured JSON logging with secret redaction and Prometheus metrics."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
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

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"), "bot[REDACTED_TELEGRAM_TOKEN]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{16,}"), "[REDACTED_API_KEY]"),
]
_SENSITIVE_LOG_KEYS = frozenset({"authorization", "api_key", "password", "token", "secret"})


def redact_sensitive_text(value: str) -> str:
    """Redact Telegram bot tokens, Bearer headers, and API keys from log strings."""
    out = value
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _redact_value(val: Any) -> Any:
    if isinstance(val, str):
        return redact_sensitive_text(val)
    if isinstance(val, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in _SENSITIVE_LOG_KEYS else _redact_value(v))
            for k, v in val.items()
        }
    if isinstance(val, list):
        return [_redact_value(item) for item in val]
    return val


def redact_secrets_processor(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Structlog processor that redacts tokens, keys, and Authorization headers."""
    return dict(_redact_value(dict(event_dict)))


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
            redact_secrets_processor,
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
