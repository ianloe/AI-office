"""Agent 2: Scheduler Agent."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")

SCHEDULER_PROMPT = (
    "You are the Scheduler Agent for Ian Loe at Tactics Solutions (Asia/Singapore). "
    "Propose clash-free meeting slots respecting focus blocks and travel buffers. "
    "Use British English and never use em dashes."
)


def find_free_slots_sgt(
    *,
    target_date: str,
    existing_events: list[dict[str, Any]],
    duration_minutes: int = 60,
    buffer_minutes: int = 30,
    max_slots: int = 3,
) -> list[dict[str, str]]:
    """Find clash-free SGT slots between 09:00 and 18:00 respecting buffer padding."""
    day = datetime.fromisoformat(f"{target_date}T00:00:00+08:00").astimezone(SGT)
    work_start = day.replace(hour=9, minute=0)
    work_end = day.replace(hour=18, minute=0)

    busy: list[tuple[datetime, datetime]] = []
    for ev in existing_events:
        s_raw = ev.get("start")
        e_raw = ev.get("end")
        if s_raw and e_raw:
            s_dt = datetime.fromisoformat(str(s_raw)).astimezone(SGT) - timedelta(
                minutes=buffer_minutes
            )
            e_dt = datetime.fromisoformat(str(e_raw)).astimezone(SGT) + timedelta(
                minutes=buffer_minutes
            )
            busy.append((s_dt, e_dt))

    slots: list[dict[str, str]] = []
    cursor = work_start
    step = timedelta(minutes=30)
    dur = timedelta(minutes=duration_minutes)

    while cursor + dur <= work_end and len(slots) < max_slots:
        candidate_end = cursor + dur
        clash = any(not (candidate_end <= b_start or cursor >= b_end) for b_start, b_end in busy)
        if not clash:
            slots.append(
                {
                    "start": cursor.isoformat(),
                    "end": candidate_end.isoformat(),
                    "timezone": "Asia/Singapore",
                }
            )
            cursor = candidate_end + timedelta(minutes=30)
        else:
            cursor += step
    return slots


class SchedulerAgent(BaseAgent):
    """Proposes clash-free SGT calendar slots and drafts meeting invites for approval."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="scheduler", system_prompt=SCHEDULER_PROMPT, **kwargs)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "propose_slots":
            target_date = str(task.payload.get("target_date", "2026-12-08"))
            cal_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="calendar.list_events",
                arguments={"date_prefix": target_date},
            )
            events = cal_resp.result.get("events", [])
            slots = find_free_slots_sgt(target_date=target_date, existing_events=events)

            title = str(
                task.payload.get(
                    "title",
                    f"Discovery Call: {task.payload.get('organisation', 'Prospective Client')}",
                )
            )
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="send_calendar_invite",
                summary=f"Propose {len(slots)} SGT slots for {title}",
                draft_payload={
                    "title": title,
                    "attendees": [task.payload.get("contact_email", "")],
                    "proposed_slots": slots,
                    "agenda": "1. Context & objectives\n2. Scope & timeline\n3. Next steps",
                },
            )
            return {
                "status": "proposed",
                "slots": slots,
                "approval_id": approval.get("approval_id"),
            }

        return {"status": "ignored", "task_type": task.task_type}
