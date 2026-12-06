"""Budget enforcement and pause/kill-switch controls."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import redis

from ts_agent_core.config import BudgetLimit

SGT = ZoneInfo("Asia/Singapore")
PAUSE_ALL_KEY = "ts:control:pause_all"


def agent_pause_key(agent_id: str) -> str:
    return f"ts:control:pause:{agent_id}"


class AgentPausedError(RuntimeError):
    """Raised when an agent or the entire system is paused."""


class BudgetExceededError(RuntimeError):
    """Raised when an agent exceeds its daily token or SGD budget."""


class BudgetAndControlGuard:
    """Checks Redis pause flags and enforces per-agent daily token and SGD caps."""

    def __init__(
        self, redis_client: redis.Redis[Any], agent_id: str, limit: BudgetLimit
    ) -> None:
        self.redis = redis_client
        self.agent_id = agent_id
        self.limit = limit

    def _today_key(self, suffix: str) -> str:
        today = datetime.now(tz=SGT).strftime("%Y-%m-%d")
        return f"ts:budget:{self.agent_id}:{today}:{suffix}"

    def assert_active(self) -> None:
        """Raise AgentPausedError if global pause-all or per-agent pause is active."""
        if self.redis.get(PAUSE_ALL_KEY) == b"1" or self.redis.get(PAUSE_ALL_KEY) == "1":
            raise AgentPausedError("Global pause-all is active")
        key = agent_pause_key(self.agent_id)
        if self.redis.get(key) in (b"1", "1"):
            raise AgentPausedError(f"Agent '{self.agent_id}' is paused")

    def assert_within_budget(self) -> None:
        """Raise BudgetExceededError if daily token or SGD limits are exhausted."""
        tokens_raw = self.redis.get(self._today_key("tokens")) or 0
        sgd_raw = self.redis.get(self._today_key("sgd")) or 0.0
        tokens = int(tokens_raw)
        sgd = float(sgd_raw)
        if tokens >= self.limit.daily_token_cap:
            raise BudgetExceededError(
                f"Agent '{self.agent_id}' reached daily token cap "
                f"({tokens}/{self.limit.daily_token_cap})"
            )
        if sgd >= self.limit.daily_sgd_cap:
            raise BudgetExceededError(
                f"Agent '{self.agent_id}' reached daily SGD cap "
                f"({sgd:.2f}/{self.limit.daily_sgd_cap:.2f})"
            )

    def record_usage(self, tokens: int, cost_sgd: float) -> None:
        """Increment daily token and SGD counters in Redis with 48h TTL."""
        tok_key = self._today_key("tokens")
        sgd_key = self._today_key("sgd")
        pipe = self.redis.pipeline()
        pipe.incrby(tok_key, tokens)
        pipe.expire(tok_key, 172800)
        pipe.incrbyfloat(sgd_key, cost_sgd)
        pipe.expire(sgd_key, 172800)
        pipe.execute()
