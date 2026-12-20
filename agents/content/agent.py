"""Agent 7: Content and Marketing Agent (drafts only, never posts)."""

from __future__ import annotations

import os
from typing import Any

import psycopg

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.llm import sanitise_british_output
from ts_agent_core.models import TaskMessage

CONTENT_PROMPT = (
    "You are the Content and Marketing Agent for Ian Loe at Tactics Solutions (Singapore). "
    "Draft LinkedIn posts, article outlines, newsletters, and speaker bios in Ian's voice. "
    "Use British English and never use em dashes. Drafts only; never post externally."
)


class ContentAgent(BaseAgent):
    """Drafts thought-leadership content and maintains the content calendar (L0 only)."""

    def __init__(self, *, database_url: str | None = None, **kwargs: Any) -> None:
        super().__init__(agent_id="content", system_prompt=CONTENT_PROMPT, **kwargs)
        self.calendar: list[dict[str, Any]] = []
        self._db_url = database_url if database_url is not None else os.getenv("DATABASE_URL")

    def _save_calendar_entry(self, entry: dict[str, Any]) -> None:
        if self._db_url:
            with psycopg.connect(self._db_url) as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO content_calendar (topic, format, scheduled_date, approval_id)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        entry["topic"],
                        entry["format"],
                        entry["scheduled_date"],
                        entry.get("approval_id"),
                    ),
                )
                conn.commit()
        else:
            self.calendar.append(entry)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "update_calendar":
            entry = {
                "topic": str(task.payload.get("topic", "Untitled")),
                "format": str(task.payload.get("format", "linkedin_post")),
                "scheduled_date": str(task.payload.get("scheduled_date", "TBD")),
                "approval_id": task.payload.get("approval_id"),
            }
            self._save_calendar_entry(entry)
            return {"status": "calendar_updated", "entry": entry}

        topic = str(task.payload.get("topic", "Practical AI Governance for Boards"))
        default_fmt = (
            "speaker_bio" if task.task_type == "draft_speaker_bio" else "linkedin_post"
        )
        format_type = str(task.payload.get("format", default_fmt))
        source_material = str(task.payload.get("source_material", ""))

        llm_resp = await self.call_llm(
            trace_id=task.trace_id,
            user_prompt=(
                f"Draft a {format_type} on '{topic}' in Ian Loe's voice.\n"
                f"Source material: {source_material}"
            ),
        )
        draft_text = sanitise_british_output(llm_resp.content)

        action_type = "draft_newsletter" if format_type == "newsletter" else "draft_linkedin_post"
        approval = await self.request_approval(
            task_id=task.task_id,
            trace_id=task.trace_id,
            action_type=action_type,
            summary=f"Content draft ({format_type}): {topic}",
            draft_payload={
                "format": format_type,
                "topic": topic,
                "draft_text": draft_text,
                "auto_post": False,
            },
        )
        self._save_calendar_entry(
            {
                "topic": topic,
                "format": format_type,
                "scheduled_date": str(task.payload.get("scheduled_date", "TBD")),
                "approval_id": approval.get("approval_id"),
            }
        )
        return {
            "status": "drafted",
            "format": format_type,
            "draft_text": draft_text,
            "approval_id": approval.get("approval_id"),
        }
