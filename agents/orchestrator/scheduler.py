"""Timed schedule dispatcher for TS-Office (runs inside Orchestrator container)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import yaml

from ts_agent_core.bus import MessageBus
from ts_agent_core.logging import get_logger
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")
log = get_logger("orchestrator.scheduler")


class JobRunStore(Protocol):
    """Records the last schedule window executed per job so restarts never double-fire."""

    def claim_window(self, job_name: str, window_key: str, trace_id: str) -> bool:
        """Atomically record window_key; return True if newly claimed, False if already run."""


class InMemoryJobRunStore:
    """In-memory job window store for tests."""

    def __init__(self) -> None:
        self._last: dict[str, str] = {}

    def claim_window(self, job_name: str, window_key: str, trace_id: str) -> bool:
        if self._last.get(job_name) == window_key:
            return False
        self._last[job_name] = window_key
        return True


class PostgresJobRunStore:
    """PostgreSQL-backed job window store using scheduler_jobs table."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url

    def claim_window(self, job_name: str, window_key: str, trace_id: str) -> bool:
        with psycopg.connect(self.database_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO scheduler_jobs (job_name, last_run_key, last_run_at, last_trace_id)
                VALUES (%s, %s, NOW(), %s)
                ON CONFLICT (job_name) DO UPDATE SET
                    last_run_key = EXCLUDED.last_run_key,
                    last_run_at = NOW(),
                    last_trace_id = EXCLUDED.last_trace_id
                WHERE scheduler_jobs.last_run_key <> EXCLUDED.last_run_key
                """,
                (job_name, window_key, trace_id),
            )
            claimed = (cur.rowcount or 0) > 0
            conn.commit()
        return claimed


def load_schedules_config(config_dir: Path | None = None) -> dict[str, Any]:
    """Load schedules block from config/settings.yaml."""
    cfg_path = (config_dir or Path("config")) / "settings.yaml"
    if not cfg_path.exists():
        return {}
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("schedules"), dict):
        result: dict[str, Any] = data["schedules"]
        return result
    return {}


def _parse_hhmm(raw: str, default: tuple[int, int]) -> tuple[int, int]:
    try:
        h_str, m_str = raw.strip().split(":", 1)
        return int(h_str), int(m_str)
    except Exception:
        return default


def run_scheduler_tick(
    *,
    now: datetime,
    bus: MessageBus,
    store: JobRunStore,
    schedules: dict[str, Any] | None = None,
) -> list[str]:
    """Evaluate due timed jobs at `now` (Asia/Singapore) and publish signed TaskMessages."""
    now_sgt = now.astimezone(SGT)
    sched = schedules if schedules is not None else load_schedules_config()
    day_key = now_sgt.strftime("%Y-%m-%d")
    hour_key = now_sgt.strftime("%Y-%m-%dT%H")
    weekday_name = now_sgt.strftime("%A").lower()

    daily_h, daily_m = _parse_hhmm(str(sched.get("daily_briefing_sgt", "07:30")), (7, 30))
    weekly_day = str(sched.get("weekly_summary_day", "Friday")).strip().lower()
    weekly_h, weekly_m = _parse_hhmm(str(sched.get("weekly_summary_sgt", "16:30")), (16, 30))
    stale_days = int(sched.get("stale_deal_days", 14))

    candidates: list[tuple[bool, str, str, str, str, dict[str, Any]]] = [
        (
            (now_sgt.hour, now_sgt.minute) >= (daily_h, daily_m),
            "daily_briefing",
            day_key,
            "orchestrator",
            "daily_briefing",
            {"date": day_key, "items": []},
        ),
        (
            weekday_name == weekly_day and (now_sgt.hour, now_sgt.minute) >= (weekly_h, weekly_m),
            "weekly_summary",
            day_key,
            "orchestrator",
            "weekly_summary",
            {"week_ending": day_key, "items": []},
        ),
        (
            (now_sgt.hour, now_sgt.minute) >= (8, 0),
            "check_stale_deals",
            day_key,
            "crm",
            "check_stale_deals",
            {"stale_days": stale_days},
        ),
        (
            (now_sgt.hour, now_sgt.minute) >= (8, 15),
            "check_overdue_invoices",
            day_key,
            "finance",
            "check_overdue_invoices",
            {},
        ),
        (
            True,
            "governance_audit_review",
            hour_key,
            "governance",
            "audit_review",
            {"events": []},
        ),
    ]

    dispatched: list[str] = []
    for is_due, job_name, window_key, target_agent, task_type, payload in candidates:
        if not is_due:
            continue
        trace_id = f"sched-{job_name}-{uuid4().hex[:8]}"
        if not store.claim_window(job_name, window_key, trace_id):
            continue
        task = TaskMessage(
            trace_id=trace_id,
            source_agent="scheduler_loop",
            target_agent=target_agent,
            task_type=task_type,
            payload=payload,
        )
        bus.publish(task)
        dispatched.append(f"{job_name}:{window_key}")
    return dispatched


async def scheduler_loop(
    *,
    bus: MessageBus,
    store: JobRunStore,
    interval_seconds: float = 30.0,
) -> None:
    """Continuously check and dispatch timed TS-Office jobs."""
    schedules = load_schedules_config()
    while True:
        try:
            dispatched = await asyncio.to_thread(
                run_scheduler_tick,
                now=datetime.now(tz=SGT),
                bus=bus,
                store=store,
                schedules=schedules,
            )
            if dispatched:
                log.info("scheduled_jobs_dispatched", jobs=dispatched)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            log.warning("scheduler_loop_error", error=str(exc))
        await asyncio.sleep(interval_seconds)
